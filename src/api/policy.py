"""Reusable fail-closed authorization decisions for Remy capabilities.

Every decision loads the active Person from policy storage, checks revocation,
loads scoped grants when needed, and writes an audit record. Missing storage,
grants, revocation data, audit, or required approval denies the action.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, record_audit
from src.api.models import (
    Conversation,
    ConversationShare,
    Message,
    Person,
    TrustGrant,
    utc_now,
)
from src.api.security import (
    OWNER_ONLY_CAPABILITIES,
    Capability,
    IdentityUnavailable,
    Principal,
    TrustRank,
    derive_capabilities,
    load_active_grants,
)


class PolicyDenied(PermissionError):
    def __init__(
        self,
        message: str,
        *,
        capability: Capability | None = None,
        resource: str | None = None,
    ) -> None:
        super().__init__(message)
        self.capability = capability
        self.resource = resource


class PolicyUnavailable(RuntimeError):
    """Raised when a fail-closed dependency is unavailable."""


@dataclass(frozen=True)
class ApprovalRequest:
    action: str
    resource: str
    parameters: Mapping[str, Any]


class ApprovalService(Protocol):
    async def approve(self, request: ApprovalRequest) -> bool: ...


@dataclass(frozen=True)
class AuthorizationResult:
    principal: Principal
    effective_rank: TrustRank
    capabilities: frozenset[Capability]


def _scope_matches(grant_scope: str, target_scope: str) -> bool:
    return grant_scope == target_scope


async def _load_person(session: AsyncSession, person_id: str) -> Person | None:
    try:
        result = await session.execute(select(Person).where(Person.id == person_id))
        return result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable(
            "Policy storage is unavailable; the action was denied."
        ) from exc


def _person_is_active(person: Person | None) -> bool:
    return person is not None and person.is_active and person.revoked_at is None


async def _load_conversation_owner(
    session: AsyncSession, conversation_id: str
) -> str | None:
    try:
        result = await session.execute(
            select(Conversation.owner_person_id).where(
                Conversation.id == conversation_id
            )
        )
        return result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable(
            "Memory ownership storage is unavailable; the action was denied."
        ) from exc


async def _load_conversation_share_access(
    session: AsyncSession, conversation_id: str, person_id: str
) -> str | None:
    try:
        result = await session.execute(
            select(ConversationShare.access_level)
            .join(Person, ConversationShare.created_by_person_id == Person.id)
            .join(Conversation, ConversationShare.conversation_id == Conversation.id)
            .where(
                ConversationShare.conversation_id == conversation_id,
                ConversationShare.shared_with_person_id == person_id,
                ConversationShare.revoked_at.is_(None),
                ConversationShare.scope == "conversation",
                or_(
                    ConversationShare.expires_at.is_(None),
                    ConversationShare.expires_at > utc_now(),
                ),
                Conversation.deleted_at.is_(None),
                Person.is_active.is_(True),
                Person.revoked_at.is_(None),
                Person.trust_rank != int(TrustRank.PUBLIC),
            )
        )
        return result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable(
            "Conversation-share storage is unavailable; the action was denied."
        ) from exc


async def _load_owner_access_conversation_ids(
    session: AsyncSession, person_id: str
) -> list[str]:
    try:
        owned = await session.execute(
            select(Conversation.id).where(
                Conversation.owner_person_id == person_id,
                Conversation.deleted_at.is_(None),
            )
        )
        shared = await session.execute(
            select(ConversationShare.conversation_id)
            .join(Person, ConversationShare.created_by_person_id == Person.id)
            .join(Conversation, ConversationShare.conversation_id == Conversation.id)
            .where(
                ConversationShare.shared_with_person_id == person_id,
                ConversationShare.revoked_at.is_(None),
                ConversationShare.scope == "conversation",
                or_(
                    ConversationShare.expires_at.is_(None),
                    ConversationShare.expires_at > utc_now(),
                ),
                Conversation.deleted_at.is_(None),
                Person.is_active.is_(True),
                Person.revoked_at.is_(None),
                Person.trust_rank != int(TrustRank.PUBLIC),
            )
        )
        return sorted(set(owned.scalars()) | set(shared.scalars()))
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable(
            "Memory ownership storage is unavailable; the action was denied."
        ) from exc


async def _load_message_actor(
    session: AsyncSession, conversation_id: str, message_id: str
) -> str | None:
    try:
        result = await session.execute(
            select(Message.actor_person_id).where(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
            )
        )
        return result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable(
            "Memory ownership storage is unavailable; the action was denied."
        ) from exc


async def _load_grants_or_deny(
    session: AsyncSession, person_id: str
) -> list[TrustGrant]:
    try:
        return await load_active_grants(session, person_id)
    except IdentityUnavailable as exc:
        raise PolicyUnavailable(
            "Grant and revocation storage is unavailable; the action was denied."
        ) from exc


async def _rollback_quietly(session: AsyncSession) -> None:
    try:
        await session.rollback()
    except Exception:  # noqa: BLE001 - rollback failure must not hide fail-closed error
        return


async def _audit_decision(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str,
    decision: str,
    resource: str,
    reason: str,
    metadata: Mapping[str, Any] | None = None,
) -> None:
    try:
        await record_audit(
            session,
            actor_id=principal.person_id,
            action=action,
            decision=decision,
            resource=resource,
            reason=reason,
            metadata=metadata,
        )
    except AuditUnavailable as exc:
        await _rollback_quietly(session)
        raise PolicyUnavailable(str(exc)) from exc


async def authorize(
    session: AsyncSession,
    principal: Principal,
    capability: Capability | str,
    *,
    resource: str,
    action: str | None = None,
    resource_scope: str | None = None,
    approval_required: bool = False,
    approval: ApprovalService | None = None,
    approval_parameters: Mapping[str, Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
    require_owner: bool = False,
) -> AuthorizationResult:
    try:
        cap = Capability(capability)
    except ValueError as exc:
        reason = f"Unknown capability: {capability}."
        await _audit_decision(
            session,
            principal,
            action=action or str(capability),
            decision="denied",
            resource=resource,
            reason=reason,
            metadata={
                "subject_id": principal.subject_id,
                "unknown_capability": str(capability),
            },
        )
        raise PolicyDenied(reason, resource=resource) from exc

    resolved_action = action or cap.value
    scope = resource_scope or resource
    audit_metadata: dict[str, Any] = {
        "capability": cap.value,
        "subject_id": principal.subject_id,
    }
    if metadata:
        audit_metadata.update(metadata)

    person = await _load_person(session, principal.person_id)
    if not _person_is_active(person):
        reason = "The authenticated identity is not active."
        await _audit_decision(
            session,
            principal,
            action=resolved_action,
            decision="denied",
            resource=resource,
            reason=reason,
            metadata=audit_metadata,
        )
        raise PolicyDenied(reason, capability=cap, resource=resource)

    assert person is not None
    effective_rank = TrustRank(max(int(principal.rank), int(person.trust_rank)))
    grants: list[TrustGrant] = []
    if effective_rank == TrustRank.TRUSTED:
        grants = await _load_grants_or_deny(session, person.id)
    allowed_capabilities = derive_capabilities(
        effective_rank,
        grants,
        principal.capabilities if principal.is_delegated else None,
    )

    if cap in OWNER_ONLY_CAPABILITIES:
        granted = effective_rank == TrustRank.OWNER and cap in allowed_capabilities
        reason = (
            f"Owner is authorized for {cap.value}."
            if granted
            else f"{cap.value} is an owner-only capability."
        )
    elif cap == Capability.CHAT:
        granted = cap in allowed_capabilities
        reason = (
            f"Rank {int(effective_rank)} is authorized for public chat."
            if granted
            else "This principal is not authorized for chat."
        )
    elif effective_rank == TrustRank.PUBLIC:
        granted = False
        reason = "Public users cannot access private resources or capabilities."
    elif effective_rank == TrustRank.OWNER:
        granted = cap in allowed_capabilities
        if (
            granted
            and cap in {Capability.MEMORY_READ, Capability.MEMORY_WRITE}
            and scope.startswith("conversation:")
        ):
            conversation_id = scope.removeprefix("conversation:")
            conversation_owner = await _load_conversation_owner(
                session, conversation_id
            )
            if conversation_owner is not None and conversation_owner != person.id:
                share_access = await _load_conversation_share_access(
                    session, conversation_id, person.id
                )
                if cap == Capability.MEMORY_WRITE:
                    shared = share_access == "write"
                    denial = (
                        "Owner memory write access requires an explicit write share."
                    )
                else:
                    shared = share_access in {"read", "write"}
                    denial = (
                        "Owner memory access is restricted to conversations owned by "
                        "or explicitly shared with the owner."
                    )
                if not shared:
                    granted = False
                    reason = denial
                else:
                    reason = (
                        f"Owner is authorized by an explicit conversation share for {cap.value}."
                    )
            else:
                reason = f"Owner is authorized for {cap.value}."
        else:
            reason = (
                f"Owner is authorized for {cap.value}."
                if granted
                else f"The delegated principal lacks {cap.value}."
            )
    else:
        if cap not in allowed_capabilities:
            granted = False
            reason = f"Rank 1 has no active grant for {cap.value}."
        else:
            matching = [
                grant
                for grant in grants
                if grant.capability == cap.value
                and _scope_matches(grant.resource_scope, scope)
            ]
            granted = bool(matching)
            reason = (
                f"Active scoped grant authorizes {cap.value} on {scope}."
                if granted
                else f"No active rank-1 grant for {cap.value} on {scope}."
            )

    if (
        granted
        and cap == Capability.MEMORY_WRITE
        and audit_metadata.get("message_role") not in (None, "user")
        and effective_rank != TrustRank.OWNER
    ):
        granted = False
        reason = "Only the owner can append non-user memory messages."

    if (
        granted
        and cap == Capability.MEMORY_WRITE
        and audit_metadata.get("require_conversation_owner")
        and scope.startswith("conversation:")
    ):
        conversation_id = scope.removeprefix("conversation:")
        conversation_owner = await _load_conversation_owner(session, conversation_id)
        if conversation_owner is not None and conversation_owner != person.id:
            granted = False
            reason = "Only the conversation owner can perform this memory action."

    if (
        granted
        and cap == Capability.MEMORY_WRITE
        and audit_metadata.get("memory_message_id")
        and effective_rank != TrustRank.OWNER
        and scope.startswith("conversation:")
    ):
        conversation_id = scope.removeprefix("conversation:")
        message_actor = await _load_message_actor(
            session, conversation_id, str(audit_metadata["memory_message_id"])
        )
        if message_actor is not None and message_actor != person.id:
            granted = False
            reason = "Only the message author or the owner can modify a memory message."

    if (
        granted
        and cap == Capability.MEMORY_WRITE
        and audit_metadata.get("memory_record_owner_person_id")
        and effective_rank != TrustRank.OWNER
        and str(audit_metadata["memory_record_owner_person_id"]) != person.id
    ):
        granted = False
        reason = "Only the memory owner or the owner can modify this memory record."

    if granted and require_owner and effective_rank != TrustRank.OWNER:
        granted = False
        reason = "Only the owner is authorized for this action."

    audit_metadata["rank"] = int(effective_rank)
    audit_metadata["resource_scope"] = scope
    audit_metadata["delegated"] = principal.is_delegated

    unavailable_message: str | None = None
    if granted and approval_required:
        if approval is None:
            granted = False
            unavailable_message = "Approval service is unavailable; the action was denied."
            reason = unavailable_message
            audit_metadata["approval"] = "unavailable"
        else:
            request = ApprovalRequest(
                action=resolved_action,
                resource=resource,
                parameters=dict(approval_parameters or {}),
            )
            try:
                approved = await approval.approve(request)
            except Exception as exc:  # noqa: BLE001 - approval failure fails closed
                await _rollback_quietly(session)
                granted = False
                unavailable_message = "Approval service is unavailable; the action was denied."
                reason = unavailable_message
                audit_metadata["approval"] = "unavailable"
                audit_metadata["approval_error"] = type(exc).__name__
            else:
                if approved:
                    audit_metadata["approval"] = "approved"
                else:
                    granted = False
                    reason = "The required approval was not granted."
                    audit_metadata["approval"] = "rejected"

    await _audit_decision(
        session,
        principal,
        action=resolved_action,
        decision="allowed" if granted else "denied",
        resource=resource,
        reason=reason,
        metadata=audit_metadata,
    )
    if not granted:
        if unavailable_message is not None:
            raise PolicyUnavailable(unavailable_message)
        raise PolicyDenied(reason, capability=cap, resource=resource)

    return AuthorizationResult(
        principal=principal,
        effective_rank=effective_rank,
        capabilities=frozenset(allowed_capabilities),
    )


async def authorize_collection(
    session: AsyncSession,
    principal: Principal,
    capability: Capability | str,
    *,
    resource: str,
    action: str | None = None,
) -> set[str] | None:
    """Authorize a collection operation; return None for all or allowed scopes."""
    try:
        cap = Capability(capability)
    except ValueError as exc:
        reason = f"Unknown capability: {capability}."
        await _audit_decision(
            session,
            principal,
            action=action or str(capability),
            decision="denied",
            resource=resource,
            reason=reason,
            metadata={
                "subject_id": principal.subject_id,
                "unknown_capability": str(capability),
            },
        )
        raise PolicyDenied(reason, resource=resource) from exc

    resolved_action = action or cap.value
    person = await _load_person(session, principal.person_id)
    if not _person_is_active(person):
        reason = "The authenticated identity is not active."
        await _audit_decision(
            session,
            principal,
            action=resolved_action,
            decision="denied",
            resource=resource,
            reason=reason,
            metadata={"capability": cap.value, "subject_id": principal.subject_id},
        )
        raise PolicyDenied(reason, capability=cap, resource=resource)

    assert person is not None
    effective_rank = TrustRank(max(int(principal.rank), int(person.trust_rank)))
    grants: list[TrustGrant] = []
    if effective_rank == TrustRank.TRUSTED:
        grants = await _load_grants_or_deny(session, person.id)
    allowed_capabilities = derive_capabilities(
        effective_rank,
        grants,
        principal.capabilities if principal.is_delegated else None,
    )

    granted = cap in allowed_capabilities
    if cap in OWNER_ONLY_CAPABILITIES and effective_rank != TrustRank.OWNER:
        granted = False
    if effective_rank == TrustRank.PUBLIC and cap != Capability.CHAT:
        granted = False
    reason = (
        f"Rank {int(effective_rank)} is authorized to list scoped {cap.value} resources."
        if granted
        else f"No active authorization for {cap.value} collection access."
    )
    scopes: set[str] | None = None
    if effective_rank == TrustRank.TRUSTED:
        scopes = {
            grant.resource_scope
            for grant in grants
            if grant.capability == cap.value
        }
    elif effective_rank == TrustRank.OWNER and cap == Capability.MEMORY_READ:
        scopes = {
            f"conversation:{conversation_id}"
            for conversation_id in await _load_owner_access_conversation_ids(
                session, person.id
            )
        }
    audit_scopes = (
        sorted(scopes)
        if scopes is not None and effective_rank == TrustRank.TRUSTED
        else None
    )

    await _audit_decision(
        session,
        principal,
        action=resolved_action,
        decision="allowed" if granted else "denied",
        resource=resource,
        reason=reason,
        metadata={
            "capability": cap.value,
            "rank": int(effective_rank),
            "subject_id": principal.subject_id,
            "delegated": principal.is_delegated,
            "scopes": audit_scopes,
        },
    )
    if not granted:
        raise PolicyDenied(reason, capability=cap, resource=resource)
    return scopes


async def authorize_public_chat(
    session: AsyncSession, principal: Principal, *, resource: str = "chat"
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.CHAT,
        resource=resource,
        action="chat.stream",
    )


async def authorize_memory_read(
    session: AsyncSession,
    principal: Principal,
    conversation_id: str,
    *,
    action: str = "memory.read",
) -> AuthorizationResult:
    scope = f"conversation:{conversation_id}"
    return await authorize(
        session,
        principal,
        Capability.MEMORY_READ,
        resource=scope,
        resource_scope=scope,
        action=action,
    )


async def authorize_memory_write(
    session: AsyncSession,
    principal: Principal,
    *,
    conversation_id: str | None = None,
    person_id: str | None = None,
    message_role: str | None = None,
    message_id: str | None = None,
    require_conversation_owner: bool = False,
    record_owner_person_id: str | None = None,
    require_owner: bool = False,
    action: str = "memory.write",
) -> AuthorizationResult:
    if conversation_id is not None:
        scope = f"conversation:{conversation_id}"
    elif person_id is not None:
        scope = f"person:{person_id}"
    else:
        raise ValueError("Memory write authorization needs a conversation or person scope.")
    metadata: dict[str, Any] = {}
    if message_role is not None:
        metadata["message_role"] = message_role
    if message_id is not None:
        metadata["memory_message_id"] = message_id
    if require_conversation_owner:
        metadata["require_conversation_owner"] = True
    if record_owner_person_id is not None:
        metadata["memory_record_owner_person_id"] = record_owner_person_id
    return await authorize(
        session,
        principal,
        Capability.MEMORY_WRITE,
        resource=scope,
        resource_scope=scope,
        action=action,
        metadata=metadata or None,
        require_owner=require_owner,
    )


async def authorize_memory_collection(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str,
    resource: str,
) -> set[str] | None:
    return await authorize_collection(
        session,
        principal,
        Capability.MEMORY_READ,
        resource=resource,
        action=action,
    )


async def authorize_tool_invocation(
    session: AsyncSession,
    principal: Principal,
    tool_name: str,
    *,
    approval: ApprovalService | None = None,
    approval_required: bool = False,
    parameters: Mapping[str, Any] | None = None,
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.TOOLS,
        resource=f"tool:{tool_name}",
        action="tool.invoke",
        approval_required=approval_required,
        approval=approval,
        approval_parameters={"tool": tool_name, **dict(parameters or {})},
    )


async def authorize_terminal_use(
    session: AsyncSession,
    principal: Principal,
    target: str,
    *,
    approval: ApprovalService | None = None,
    approval_required: bool = True,
    command_hash: str | None = None,
) -> AuthorizationResult:
    resource = f"terminal:{target}"
    if approval_required and (not command_hash or not command_hash.strip()):
        reason = "An exact command hash is required for terminal approval."
        await _audit_decision(
            session,
            principal,
            action="terminal.execute",
            decision="denied",
            resource=resource,
            reason=reason,
            metadata={
                "capability": Capability.TERMINAL.value,
                "subject_id": principal.subject_id,
            },
        )
        raise PolicyDenied(reason, capability=Capability.TERMINAL, resource=resource)
    parameters: dict[str, Any] = {"target": target}
    if command_hash is not None:
        parameters["command_hash"] = command_hash
    return await authorize(
        session,
        principal,
        Capability.TERMINAL,
        resource=resource,
        action="terminal.execute",
        approval_required=approval_required,
        approval=approval,
        approval_parameters=parameters,
    )


async def authorize_file_access(
    session: AsyncSession,
    principal: Principal,
    path: str,
    *,
    mode: str = "read",
) -> AuthorizationResult:
    if mode not in {"read", "list", "write", "delete"}:
        reason = f"Unknown file access mode: {mode}."
        await _audit_decision(
            session,
            principal,
            action="file.access",
            decision="denied",
            resource=f"file:{path}",
            reason=reason,
            metadata={
                "capability": Capability.FILES.value,
                "subject_id": principal.subject_id,
                "mode": mode,
            },
        )
        raise PolicyDenied(
            reason, capability=Capability.FILES, resource=f"file:{path}"
        )
    return await authorize(
        session,
        principal,
        Capability.FILES,
        resource=f"file:{path}",
        action=f"file.{mode}",
        metadata={"mode": mode},
    )


async def authorize_calendar_access(
    session: AsyncSession,
    principal: Principal,
    calendar_id: str,
    *,
    mode: str = "read",
) -> AuthorizationResult:
    if mode not in {"read", "write"}:
        reason = f"Unknown calendar access mode: {mode}."
        await _audit_decision(
            session,
            principal,
            action="calendar.access",
            decision="denied",
            resource=f"calendar:{calendar_id}",
            reason=reason,
            metadata={
                "capability": Capability.CALENDAR.value,
                "subject_id": principal.subject_id,
                "mode": mode,
            },
        )
        raise PolicyDenied(
            reason, capability=Capability.CALENDAR, resource=f"calendar:{calendar_id}"
        )
    return await authorize(
        session,
        principal,
        Capability.CALENDAR,
        resource=f"calendar:{calendar_id}",
        action=f"calendar.{mode}",
        metadata={"mode": mode},
    )


async def authorize_code_assistance(
    session: AsyncSession,
    principal: Principal,
    target: str = "code",
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.CODE,
        resource=f"code:{target}",
        action="code.assist",
    )


async def authorize_external_message(
    session: AsyncSession,
    principal: Principal,
    *,
    channel: str,
    recipient: str,
    content_hash: str | None = None,
    approval: ApprovalService | None = None,
) -> AuthorizationResult:
    resource = f"message:{channel}:{recipient}"
    if not content_hash or not content_hash.strip():
        reason = "An exact content hash is required for external-message approval."
        await _audit_decision(
            session,
            principal,
            action="external_message.send",
            decision="denied",
            resource=resource,
            reason=reason,
            metadata={
                "capability": Capability.EXTERNAL_MESSAGE.value,
                "subject_id": principal.subject_id,
            },
        )
        raise PolicyDenied(
            reason, capability=Capability.EXTERNAL_MESSAGE, resource=resource
        )
    parameters: dict[str, Any] = {
        "channel": channel,
        "recipient": recipient,
        "content_hash": content_hash,
    }
    return await authorize(
        session,
        principal,
        Capability.EXTERNAL_MESSAGE,
        resource=resource,
        action="external_message.send",
        approval_required=True,
        approval=approval,
        approval_parameters=parameters,
    )


async def authorize_delegation(
    session: AsyncSession,
    principal: Principal,
    *,
    target: str = "subagent",
    requested_rank: int | None = None,
    requested_capabilities: list[str] | tuple[str, ...] | None = None,
) -> Principal:
    """Authorize a sub-agent and return a principal that cannot exceed the caller."""
    resource = f"delegation:{target}"
    result = await authorize(
        session,
        principal,
        Capability.DELEGATION,
        resource=resource,
        action="delegation.start",
    )
    base_rank = result.effective_rank
    available = set(result.capabilities)
    denied_reason: str | None = None
    delegated_rank = base_rank

    if requested_rank is not None:
        try:
            requested = TrustRank(int(requested_rank))
        except ValueError:
            denied_reason = "Unknown delegation rank."
        else:
            if int(requested) < int(base_rank):
                denied_reason = "Delegation cannot elevate rank."
            else:
                delegated_rank = requested

    requested_set: set[Capability] | None = None
    if requested_capabilities is not None:
        try:
            requested_set = {Capability(item) for item in requested_capabilities}
        except ValueError:
            denied_reason = denied_reason or "Unknown delegated capability."
        else:
            if not requested_set <= available:
                denied_reason = (
                    denied_reason
                    or "Delegation cannot grant capabilities outside the caller's authority."
                )

    if denied_reason is not None:
        await _audit_decision(
            session,
            principal,
            action="delegation.start",
            decision="denied",
            resource=resource,
            reason=denied_reason,
            metadata={
                "capability": Capability.DELEGATION.value,
                "requested_rank": requested_rank,
                "requested_capabilities": requested_capabilities,
            },
        )
        raise PolicyDenied(denied_reason, capability=Capability.DELEGATION, resource=resource)

    delegated_capabilities = set(requested_set if requested_set is not None else available)
    if delegated_rank == TrustRank.PUBLIC:
        delegated_capabilities &= {Capability.CHAT}
    if delegated_rank != TrustRank.OWNER:
        delegated_capabilities -= OWNER_ONLY_CAPABILITIES

    return Principal(
        person_id=principal.person_id,
        subject_id=principal.subject_id,
        rank=delegated_rank,
        capabilities=frozenset(delegated_capabilities),
        auth_source=f"delegated:{principal.auth_source}",
        delegated_from_person_id=(
            principal.delegated_from_person_id or principal.person_id
        ),
    )


async def authorize_profile_admin(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str = "profile.admin",
    resource: str = "profiles",
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.PROFILE_ADMIN,
        resource=resource,
        action=action,
    )


async def authorize_grant_management(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str = "grant.manage",
    resource: str = "grants",
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.GRANT_MANAGE,
        resource=resource,
        action=action,
    )


async def authorize_rank_change(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str = "rank.change.authorize",
    resource: str = "people",
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.RANK_CHANGE,
        resource=resource,
        action=action,
    )


async def authorize_identity_management(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str = "identity.manage",
    resource: str = "identities",
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.IDENTITY_MANAGE,
        resource=resource,
        action=action,
    )


async def authorize_approval_management(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str = "approval.manage",
    resource: str = "approvals",
) -> AuthorizationResult:
    return await authorize(
        session,
        principal,
        Capability.APPROVAL_MANAGE,
        resource=resource,
        action=action,
    )


__all__ = [
    "ApprovalRequest",
    "ApprovalService",
    "AuthorizationResult",
    "PolicyDenied",
    "PolicyUnavailable",
    "authorize",
    "authorize_approval_management",
    "authorize_calendar_access",
    "authorize_code_assistance",
    "authorize_collection",
    "authorize_delegation",
    "authorize_external_message",
    "authorize_file_access",
    "authorize_grant_management",
    "authorize_identity_management",
    "authorize_memory_collection",
    "authorize_memory_read",
    "authorize_memory_write",
    "authorize_profile_admin",
    "authorize_public_chat",
    "authorize_rank_change",
    "authorize_terminal_use",
    "authorize_tool_invocation",
]
