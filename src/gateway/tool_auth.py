"""Centralized tool authorization for Hermes tool execution.

Every Hermes tool invocation passes through this module. It enforces:

1. Name-level capability allowlist (tool must be in the session's allowed set).
2. Approval-gated execution for consequential tools (terminal, file write/delete,
   code execution, external messages).
3. Exact parameter binding: an approval is tied to the exact action, resource, and
   parameter hash, and is single-use (consumed atomically at check time).

All authorization decisions are recorded in the audit log. The service fails
closed: if authorization cannot be verified, the tool call is blocked.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any

from src.api.approvals import PersistentApprovalService
from src.api.audit import AuditUnavailable
from src.api.db import SessionFactory
from src.api.models import Person
from src.api.policy import (
    Capability,
    PolicyDenied,
    PolicyUnavailable,
    authorize,
)
from src.api.security import Principal, TrustRank


# Tools whose invocation requires an explicit, exact-match approval before
# execution. Maps Hermes tool name -> (action, capability).
APPROVAL_REQUIRED_TOOLS: dict[str, tuple[str, Capability]] = {
    "terminal": ("terminal.execute", Capability.TERMINAL),
    "execute_code": ("code.execute", Capability.CODE),
    "write_file": ("file.write", Capability.FILES),
    "delete_file": ("file.delete", Capability.FILES),
    "patch": ("file.write", Capability.FILES),
}

# Tools that are always blocked for non-owners regardless of grants.
OWNER_ONLY_TOOLS: frozenset[str] = frozenset({
    "computer_use",
    "browser_exec",
    "cronjob_manage",
    "manage_connections",
})


@dataclass(frozen=True)
class AuthDecision:
    allowed: bool
    reason: str
    action: str | None = None
    resource: str | None = None
    consumed_approval: bool = False


@dataclass
class _SessionAuthState:
    """Per-session authorization state, populated before the agent runs."""

    person_id: str
    subject_id: str
    rank: TrustRank
    capabilities: frozenset
    # (action, resource, parameters_json) -> True when a valid, unconsumed
    # approval exists. Populated lazily on first approval-required tool call.
    _approval_cache: dict[str, bool] = field(default_factory=dict)
    _cache_lock: threading.Lock = field(default_factory=threading.Lock)


# Process-global, keyed by Hermes session id. Written before the agent starts,
# cleared after the agent finishes. Access guarded by _AUTH_STATE_LOCK.
_AUTH_STATE: dict[str, _SessionAuthState] = {}
_AUTH_STATE_LOCK = threading.Lock()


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
    if action in {"file.write", "file.delete"}:
        return {
            "tool": tool_name,
            "path": args.get("path", "unknown"),
            "content_hash": _parameter_hash({"content": args.get("content", "")}),
        }
    return {"tool": tool_name}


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
            except Exception:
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
            except Exception:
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

    Runs the full async authorization check in a new event loop. Fails closed.
    """
    args = args or {}
    with _AUTH_STATE_LOCK:
        auth_state = _AUTH_STATE.get(session_id)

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

    # Tools not requiring approval proceed if they passed the allowlist check.
    action_cap = _action_for_tool(tool_name)
    if action_cap is None:
        return AuthDecision(allowed=True, reason="No approval required.")

    try:
        return asyncio.run(_async_authorize(SessionFactory, auth_state, tool_name, args))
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
    """Populate authorization state for a Hermes session (called before the agent runs)."""
    with _AUTH_STATE_LOCK:
        _AUTH_STATE[session_id] = _SessionAuthState(
            person_id=person_id,
            subject_id=subject_id,
            rank=rank,
            capabilities=capabilities,
        )


def clear_session_auth_state(session_id: str) -> None:
    """Clear authorization state for a Hermes session (called after the agent finishes)."""
    with _AUTH_STATE_LOCK:
        _AUTH_STATE.pop(session_id, None)


def get_session_auth_state(session_id: str) -> _SessionAuthState | None:
    """Return the authorization state for a session, if any."""
    with _AUTH_STATE_LOCK:
        return _AUTH_STATE.get(session_id)


# SQLAlchemy select helper (avoids a circular import at module load).
def select_person(person_id: str):
    from sqlalchemy import select

    return select(Person).where(Person.id == person_id)
