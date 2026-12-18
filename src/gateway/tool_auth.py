"""Centralized tool authorization for Hermes tool execution.

Every Hermes tool invocation passes through this module. It enforces:

1. Name-level capability allowlist (tool must be in the session's allowed set).
2. Approval-gated execution for consequential tools (terminal, file write,
   code execution, external messages).
3. Exact parameter binding: an approval is tied to the exact action, resource,
   and parameter hash, and is single-use (consumed atomically at check time).

All authorization decisions are recorded in the audit log by the policy engine.
The service fails closed: if authorization cannot be verified, the tool call is
blocked.

Authorization context uses :class:`contextvars.ContextVar` rather than
``threading.local()``.  Hermes's pre_tool_call hooks run on daemon worker
threads spawned by :func:`hermes_cli.plugins_dispatch.PluginDispatchMixin._
run_hook_callback_bounded`, which copies the caller's context via
``contextvars.copy_context()`` and runs the callback inside it.  A
``threading.local()`` value set on the gateway worker thread would NOT be
visible on the hook worker thread; a ContextVar IS propagated.

Each Hermes execution binds an immutable authorization context before the
agent runs and clears it afterwards, so concurrent requests on the same or
different threads never leak identity or permissions.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from src.api.approvals import PersistentApprovalService
from src.api.db import SessionFactory
from src.api.models import Person
from src.api.policy import (
    Capability,
    PolicyDenied,
    PolicyUnavailable,
    authorize,
)
from src.api.security import Principal, TrustRank

# Complete Hermes tool authorization inventory.
#
# Every registered Hermes tool must have one explicit classification:
#   PUBLIC_SAFE      - Read-only or session-scoped; no approval needed
#   GRANTED_CONTACT  - Requires an explicit grant (contact capability); no approval
#   OWNER_ONLY       - Only trust_rank 0 (owner) may invoke
#   APPROVAL_REQUIRED - Requires exact-match, single-use approval before execution
#   DENIED           - Never allowed; internal or unsafe
#
# Unknown tools default to DENIED (fail-closed). No permissive fallback.
#
# Derived sets:
#   APPROVAL_REQUIRED_TOOLS - tool name -> (action, capability) for exact-parameter binding
#   OWNER_ONLY_TOOLS        - frozenset of tool names blocked for non-owners
#
# Legacy aliases (see hermes_cli/tools/calls.py::_LEGACY_TOOL_ALIASES):
#   "cronjob" -> "cronjob_manage", "process" -> "process_manage",
#   "tour" -> "gui_tour", "tip" -> "show_tip",
#   TODO_LEGACY_ALIASES -> "todo_list".

TOOL_CLASSIFICATION: dict[str, str] = {
    # --- Approval-required (consequential, exact-parameter binding) ---
    "terminal": "approval_required",
    "execute_code": "approval_required",
    "write_file": "approval_required",
    "patch": "approval_required",
    "process_manage": "approval_required",

    # --- Owner-only (powerful host-level capabilities; never delegated to rank 1) ---
    # These are checked for rank before the classification-based decision.
    # process_manage is also approval_required: owner rank is checked first,
    # then the exact-parameter approval check applies.
    "computer_use": "owner_only",
    "browser_exec": "owner_only",
    "cronjob_manage": "owner_only",
    "cronjob": "owner_only",           # legacy alias
    "manage_connections": "owner_only",
    "delegate_task": "owner_only",
    "skill_manage": "owner_only",

    # --- Granted-contact capabilities (require explicit grant; no approval) ---
    "web_search": "granted_contact",
    "web_extract": "granted_contact",
    "image_generate": "granted_contact",
    "video_generate": "granted_contact",
    "connector-account-operation": "granted_contact",

    # --- Public-safe (read-only or session-scoped; no approval needed) ---
    "read_file": "public_safe",
    "search_files": "public_safe",
    "read_terminal": "public_safe",
    "memory": "public_safe",
    "todo_list": "public_safe",
    "session_search": "public_safe",
    "clarify": "public_safe",
    "react_to_message": "public_safe",
    "set_theme": "public_safe",
    "show_tip": "public_safe",
    "vision_analyze": "public_safe",
    "video_analyze": "public_safe",
    "close_terminal": "public_safe",
    "read_window_below": "public_safe",
    "browser_dialog": "public_safe",
    "gui_tour": "public_safe",
    "tour": "public_safe",             # legacy alias
    "tip": "public_safe",              # legacy alias
    "skills_list": "public_safe",
    "skill_view": "public_safe",
    "focus_pane": "public_safe",
    "drive_preview": "public_safe",
    "discord-caps-detect": "public_safe",

    # --- Denied or unsupported (internal tools; never exposed to agents) ---
    "browser_cdp": "denied",
    "browser_vault": "denied",
    "cronjob-run-heartbeat": "denied",
    "cua-driver-loop": "denied",
    "desktop_preview": "denied",
    "desktop_project": "denied",
    "fal-result-wait": "denied",
    "hermes-agent": "denied",
    "hermes-cua-daemon-stderr": "denied",
    "hermes-kernel-idle-reaper": "denied",
    "hermes-parent-watchdog": "denied",
    "install parent path": "denied",
    "install path": "denied",
    "__main__": "denied",
    "manage_catalog": "denied",
    "mcp-event-loop": "denied",
    "mcp-oauth-cb-close": "denied",
    "mcp-stderr": "denied",
    "setup_beat": "denied",
    "skill name": "denied",
    "annotate_preview": "denied",
    "bundle file path": "denied",
    "check-fn-probe": "denied",
    "text_to_speech": "denied",
}

# Derived: tools requiring exact-match, single-use approval.
APPROVAL_REQUIRED_TOOLS: dict[str, tuple[str, Capability]] = {
    "terminal": ("terminal.execute", Capability.TERMINAL),
    "execute_code": ("code.execute", Capability.CODE),
    "write_file": ("file.write", Capability.FILES),
    "patch": ("file.write", Capability.FILES),
    "process_manage": ("terminal.process_manage", Capability.TERMINAL),
}

# Derived: tools blocked for non-owners regardless of grants.
# Includes all tools classified as owner_only, plus process_manage which is
# both owner-only AND approval-required (owner rank is checked first, then
# exact-parameter approval applies).
OWNER_ONLY_TOOLS: frozenset[str] = frozenset({
    name for name, cls in TOOL_CLASSIFICATION.items() if cls == "owner_only"
}) | {"process_manage"}


@dataclass(frozen=True)
class AuthDecision:
    allowed: bool
    reason: str
    action: str | None = None
    resource: str | None = None
    consumed_approval: bool = False


@dataclass
class _SessionAuthState:
    """Per-session authorization state, populated before the agent runs.

    Stored in a ContextVar so it propagates to Hermes's hook worker threads.
    """

    session_id: str
    person_id: str
    subject_id: str
    rank: TrustRank
    capabilities: frozenset
    # (action, resource, parameters_json) -> True when a valid, unconsumed
    # approval exists. Populated lazily on first approval-required tool call.
    _approval_cache: dict[str, bool] = field(default_factory=dict)
    _cache_lock: threading.Lock = field(default_factory=threading.Lock)


# ContextVar holding the auth state for the current Hermes execution.
# Hermes copies this context into its hook worker threads, so the pre_tool_call
# callback sees the correct per-execution identity.
_auth_state_var: ContextVar[_SessionAuthState | None] = ContextVar(
    "_remy_auth_state", default=None
)

# Secondary index by session_id for direct (non-Hermes) callers of authorize_sync.
# Guarded by _SESSION_STATE_LOCK; not the primary authorization path.
_SESSION_STATE: dict[str, _SessionAuthState] = {}
_SESSION_STATE_LOCK = threading.Lock()


def _parameter_hash(parameters: dict[str, Any]) -> str:
    """Stable hash of tool arguments for approval binding."""
    encoded = json.dumps(parameters, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _action_for_tool(tool_name: str) -> tuple[str, Capability] | None:
    """Return the (action, capability) for a tool that requires approval."""
    return APPROVAL_REQUIRED_TOOLS.get(tool_name)


def _resource_for_action(action: str, parameters: dict[str, Any]) -> str:
    """Build the policy resource string for an action."""
    if action == "terminal.execute":
        target = parameters.get("target", "unknown")
        return f"terminal:{target}"
    if action == "code.execute":
        return f"code:{parameters.get('target', 'unknown')}"
    if action == "terminal.process_manage":
        return f"terminal:process:{parameters.get('action', 'unknown')}"
    if action in {"file.write", "file.delete"}:
        path = parameters.get("path", "unknown")
        return f"file:{path}"
    return f"tool:{action}"


def _parameters_for_action(
    action: str, tool_name: str, args: dict[str, Any]
) -> dict[str, Any]:
    """Build the exact parameter dict for an approval request."""
    if action == "terminal.execute":
        return {
            "tool": tool_name,
            "target": args.get("target", "unknown"),
            "command_hash": _parameter_hash({"command": args.get("command", "")}),
        }
    if action == "code.execute":
        return {
            "tool": tool_name,
            "target": args.get("target", "unknown"),
            "code_hash": _parameter_hash({"code": args.get("code", "")}),
        }
    if action == "terminal.process_manage":
        return {
            "tool": tool_name,
            "target": args.get("target", "unknown"),
            "process_action": args.get("action", "unknown"),
        }
    if action in {"file.write", "file.delete"}:
        return {
            "tool": tool_name,
            "path": args.get("path", "unknown"),
            "content_hash": _parameter_hash({"content": args.get("content", "")}),
        }
    return {"tool": tool_name}


def _run_async(coro: Any) -> Any:
    """Run an async coroutine from a synchronous context, safely.

    Creates a new event loop if none is running in the current thread. If an
    event loop is already running (e.g. Hermes set one up in this worker
    thread), raises RuntimeError rather than crashing with a nested-loop error.
    The caller should treat this as an authorization failure (fail closed).
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # No running loop: safe to create one and run the coroutine.
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            return loop.run_until_complete(coro)
        finally:
            asyncio.set_event_loop(None)
            loop.close()
    # A running loop exists in this thread. asyncio.run() and
    # loop.run_until_complete() both fail on a running loop. Fail closed.
    raise RuntimeError(
        "Cannot run async authorization from within a running event loop."
    )


async def _async_authorize(
    session_factory: Any,
    auth_state: _SessionAuthState,
    tool_name: str,
    args: dict[str, Any],
) -> AuthDecision:
    """Run the full async authorization check (called from the sync hook thread).

    Creates its own async session, checks capability + approval, consumes the
    approval atomically when granted. Fails closed on any error.
    """
    action_cap = _action_for_tool(tool_name)
    if action_cap is None:
        # No approval required for this tool; capability already checked at the
        # allowlist level.
        return AuthDecision(allowed=True, reason="No approval required.")

    action, capability = action_cap
    parameters = _parameters_for_action(action, tool_name, args)
    resource = _resource_for_action(action, parameters)

    # Idempotency key for the in-memory cache.
    cache_key = f"{auth_state.person_id}:{action}:{resource}:{_parameter_hash(parameters)}"

    with auth_state._cache_lock:
        cached = auth_state._approval_cache.get(cache_key)
        if cached is False:
            return AuthDecision(
                allowed=False,
                reason="No valid approval for this action and parameters.",
                action=action,
                resource=resource,
            )
        if cached is True:
            # Already consumed in this session; treat as used up.
            return AuthDecision(
                allowed=False,
                reason="Approval already consumed for this action.",
                action=action,
                resource=resource,
            )

    async with session_factory() as session:
        try:
            # Load the person to build a principal.
            result = await session.execute(
                select_person(auth_state.person_id)
            )
            person = result.scalar_one_or_none()
            if person is None:
                await session.commit()
                return AuthDecision(
                    allowed=False,
                    reason="Person not found.",
                    action=action,
                    resource=resource,
                )

            principal = Principal(
                person_id=auth_state.person_id,
                subject_id=auth_state.subject_id,
                rank=auth_state.rank,
                capabilities=auth_state.capabilities,
                auth_source="tool-invoke",
            )

            approval_service = PersistentApprovalService(session, auth_state.person_id)

            await authorize(
                session,
                principal,
                capability,
                resource=resource,
                action=action,
                approval_required=True,
                approval=approval_service,
                approval_parameters=parameters,
            )

            # Approval was consumed atomically by authorize(). Mark in cache.
            with auth_state._cache_lock:
                auth_state._approval_cache[cache_key] = True

            await session.commit()

            return AuthDecision(
                allowed=True,
                reason="Authorized.",
                action=action,
                resource=resource,
                consumed_approval=True,
            )
        except PolicyDenied as exc:
            # Commit to persist the audit record for the denial.
            try:
                await session.commit()
            except Exception:  # noqa: BLE001 - fail closed on commit error
                await session.rollback()
            with auth_state._cache_lock:
                auth_state._approval_cache[cache_key] = False
            return AuthDecision(
                allowed=False,
                reason=str(exc),
                action=action,
                resource=resource,
            )
        except PolicyUnavailable as exc:
            try:
                await session.commit()
            except Exception:  # noqa: BLE001 - fail closed on commit error
                await session.rollback()
            return AuthDecision(
                allowed=False,
                reason=f"Authorization unavailable: {exc}",
                action=action,
                resource=resource,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed on any error
            await session.rollback()
            return AuthDecision(
                allowed=False,
                reason=f"Authorization error: {type(exc).__name__}",
                action=action,
                resource=resource,
            )


def authorize_sync(
    session_id: str,
    tool_name: str,
    args: dict[str, Any] | None,
) -> AuthDecision:
    """Synchronous entry point for the pre_tool_call hook.

    Reads authorization state from the ContextVar (propagated by Hermes into
    its hook worker threads) and falls back to a session_id-keyed dict for
    direct callers. Fails closed: missing state, event-loop conflict, or any
    error results in denial.
    """
    args = args or {}

    # Primary: read from ContextVar. Hermes copies the calling context into its
    # hook worker threads, so the pre_tool_call callback sees the correct
    # per-execution identity.
    auth_state = _auth_state_var.get()

    # Fallback: direct callers may look up by session_id.
    if auth_state is None or auth_state.session_id != session_id:
        with _SESSION_STATE_LOCK:
            fallback = _SESSION_STATE.get(session_id)
        if auth_state is None:
            auth_state = fallback
        elif auth_state.session_id != session_id:
            # ContextVar state exists but doesn't match the requested session_id.
            # This is a session_id mismatch — deny to prevent spoofing.
            return AuthDecision(
                allowed=False,
                reason=f"Authorization state session mismatch: expected {session_id}, "
                       f"got {auth_state.session_id}.",
                action=f"tool:{tool_name}",
                resource=f"tool:{tool_name}",
            )

    if auth_state is None:
        return AuthDecision(
            allowed=False,
            reason="No authorization state for this session.",
        )

    # Owner-only tools are always blocked for non-owners.
    if tool_name in OWNER_ONLY_TOOLS and auth_state.rank != TrustRank.OWNER:
        return AuthDecision(
            allowed=False,
            reason=f"Tool '{tool_name}' is owner-only.",
            action=f"tool:{tool_name}",
            resource=f"tool:{tool_name}",
        )

    # Classification-based authorization: unknown tools default to denied.
    classification = TOOL_CLASSIFICATION.get(tool_name)
    if classification is None:
        # Unknown tool: fail-closed.
        return AuthDecision(
            allowed=False,
            reason=f"Tool '{tool_name}' is not classified in Remy policy.",
            action=f"tool:{tool_name}",
            resource=f"tool:{tool_name}",
        )
    if classification == "denied":
        return AuthDecision(
            allowed=False,
            reason=f"Tool '{tool_name}' is denied by Remy policy.",
            action=f"tool:{tool_name}",
            resource=f"tool:{tool_name}",
        )
    if classification in {"public_safe", "granted_contact"}:
        # Public-safe or granted-contact tools proceed (allowlist checked upstream).
        return AuthDecision(allowed=True, reason=f"Tool '{tool_name}' is {classification}.")
    if classification == "approval_required":
        # Falls through to exact-parameter approval check below.
        pass
    elif classification == "owner_only":
        # Already passed the owner-only rank check above. Owner-only tools
        # that do not require approval are allowed.
        return AuthDecision(
            allowed=True,
            reason=f"Tool '{tool_name}' is owner-only and rank check passed.",
            action=f"tool:{tool_name}",
            resource=f"tool:{tool_name}",
        )
    # public_safe / granted_contact already returned above.
    action_cap = _action_for_tool(tool_name)
    if action_cap is None:
        # Should not happen: all approval_required tools are in APPROVAL_REQUIRED_TOOLS.
        return AuthDecision(
            allowed=False,
            reason=f"Tool '{tool_name}' has no approval mapping.",
            action=f"tool:{tool_name}",
            resource=f"tool:{tool_name}",
        )

    try:
        return _run_async(_async_authorize(SessionFactory, auth_state, tool_name, args))
    except RuntimeError as exc:
        # Event loop conflict or other runtime error — fail closed.
        return AuthDecision(
            allowed=False,
            reason=f"Authorization service unavailable: {exc}",
            action=f"tool:{tool_name}",
            resource=f"tool:{tool_name}",
        )
    except Exception as exc:  # noqa: BLE001 - fail closed
        return AuthDecision(
            allowed=False,
            reason=f"Authorization service error: {type(exc).__name__}",
            action=f"tool:{tool_name}",
            resource=f"tool:{tool_name}",
        )


def set_session_auth_state(
    session_id: str,
    *,
    person_id: str,
    subject_id: str,
    rank: TrustRank,
    capabilities: frozenset,
) -> None:
    """Bind authorization state for a Hermes execution.

    Stored in a ContextVar so it propagates to Hermes's hook worker threads.
    Also registered in the session dict for direct callers. Call
    :func:`clear_session_auth_state` when the execution ends.
    """
    state = _SessionAuthState(
        session_id=session_id,
        person_id=person_id,
        subject_id=subject_id,
        rank=rank,
        capabilities=capabilities,
    )
    _auth_state_var.set(state)
    with _SESSION_STATE_LOCK:
        _SESSION_STATE[session_id] = state


def clear_session_auth_state(session_id: str) -> None:
    """Clear authorization state after a Hermes execution ends.

    Resets the ContextVar and removes the session from the secondary index.
    Safe to call multiple times; missing state is not an error.
    """
    _auth_state_var.set(None)
    with _SESSION_STATE_LOCK:
        _SESSION_STATE.pop(session_id, None)


def get_session_auth_state(session_id: str) -> _SessionAuthState | None:
    """Return the authorization state for a session, if any."""
    state = _auth_state_var.get()
    if state is not None and state.session_id == session_id:
        return state
    with _SESSION_STATE_LOCK:
        return _SESSION_STATE.get(session_id)


# SQLAlchemy select helper (avoids a circular import at module load).
def select_person(person_id: str):
    from sqlalchemy import select

    return select(Person).where(Person.id == person_id)
