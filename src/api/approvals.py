"""Persistent approval requests and exact-match approval consumption."""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, add_audit_event
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.models import Approval, new_id, utc_now
from src.api.policy import (
    ApprovalRequest,
    PolicyDenied,
    PolicyUnavailable,
    authorize_approval_management,
)
from src.api.security import Principal

APPROVAL_STATUSES = frozenset({"pending", "approved", "denied"})
SENSITIVE_KEY_PARTS = frozenset(
    {
        "token",
        "secret",
        "password",
        "passwd",
        "authorization",
        "credential",
        "credentials",
        "bearer",
        "apikey",
        "api_key",
        "private_key",
        "cookie",
        "session",
    }
)
SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"(?i)\bbasic\s+\S+"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:sk|pk)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{8,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
)
MAX_PARAMETERS_JSON_LENGTH = 16_384
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _reject_secret_string(value: str) -> None:
    if any(pattern.search(value) for pattern in SENSITIVE_VALUE_PATTERNS):
        raise InvalidRequest(
            "Approval parameters must not contain secrets or bearer tokens."
        )


def _validate_parameter_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        raise InvalidRequest("Approval parameters are nested too deeply.")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidRequest("Approval parameters must contain finite numbers only.")
        return value
    if isinstance(value, str):
        _reject_secret_string(value)
        return value
    if isinstance(value, list):
        return [_validate_parameter_value(item, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key:
                raise InvalidRequest("Approval parameter keys must be non-empty strings.")
            parts = [part for part in re.split(r"[^a-z0-9]+", key.lower()) if part]
            if any(part in SENSITIVE_KEY_PARTS for part in parts):
                raise InvalidRequest(
                    "Approval parameters must not contain secrets or credentials."
                )
            _reject_secret_string(key)
            cleaned[key] = _validate_parameter_value(item, depth=depth + 1)
        return cleaned
    raise InvalidRequest("Approval parameters must be JSON values.")


def _canonical_parameters(parameters: dict[str, Any] | None) -> str:
    if parameters is None:
        parameters = {}
    if not isinstance(parameters, dict):
        raise InvalidRequest("Approval parameters must be an object.")
    cleaned = _validate_parameter_value(parameters)
    try:
        encoded = json.dumps(
            cleaned, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("Approval parameters must be JSON serializable.") from exc
    if len(encoded) > MAX_PARAMETERS_JSON_LENGTH:
        raise InvalidRequest("Approval parameters are too large.")
    return encoded


def _clean_identifier(value: str | None, label: str, *, max_length: int) -> str | None:
    if value is None:
        return None
    clean = value.strip()
    if not clean or len(clean) > max_length or not IDENTIFIER_PATTERN.fullmatch(clean):
        raise InvalidRequest(f"The {label} is invalid.")
    return clean


def approval_parameters(approval: Approval) -> dict[str, Any]:
    try:
        decoded = json.loads(approval.parameters_json or "{}")
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _is_expired(approval: Approval, now: datetime) -> bool:
    expires_at = approval.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= now


class PersistentApprovalService:
    """ApprovalService that consumes one exact, unexpired approved request."""

    def __init__(self, session: AsyncSession, requester_person_id: str) -> None:
        self.session = session
        self.requester_person_id = requester_person_id

    async def approve(self, request: ApprovalRequest) -> bool:
        parameters_json = _canonical_parameters(dict(request.parameters))
        now = utc_now()
        try:
            candidate = (
                select(Approval.id)
                .where(
                    Approval.requested_by_person_id == self.requester_person_id,
                    Approval.action == request.action,
                    Approval.resource == request.resource,
                    Approval.parameters_json == parameters_json,
                    Approval.status == "approved",
                    Approval.consumed_at.is_(None),
                    Approval.expires_at > now,
                )
                .order_by(Approval.decided_at, Approval.id)
                .limit(1)
            )
            consumed = await self.session.execute(
                update(Approval)
                .where(
                    Approval.id.in_(candidate),
                    Approval.status == "approved",
                    Approval.consumed_at.is_(None),
                    Approval.expires_at > now,
                )
                .values(consumed_at=now)
                .returning(Approval.id)
            )
            approval_id = consumed.scalar_one_or_none()
            if approval_id is None:
                expired_candidate = (
                    select(Approval.id)
                    .where(
                        Approval.requested_by_person_id == self.requester_person_id,
                        Approval.action == request.action,
                        Approval.resource == request.resource,
                        Approval.parameters_json == parameters_json,
                        Approval.status == "approved",
                        Approval.consumed_at.is_(None),
                        Approval.expired_at.is_(None),
                        Approval.expires_at <= now,
                    )
                    .order_by(Approval.decided_at, Approval.id)
                    .limit(1)
                )
                expired = await self.session.execute(
                    update(Approval)
                    .where(
                        Approval.id.in_(expired_candidate),
                        Approval.consumed_at.is_(None),
                        Approval.expired_at.is_(None),
                        Approval.expires_at <= now,
                    )
                    .values(expired_at=now)
                    .returning(Approval.id)
                )
                expired_id = expired.scalar_one_or_none()
                if expired_id is not None:
                    await add_audit_event(
                        self.session,
                        actor_id=self.requester_person_id,
                        action="approval.expire",
                        decision="denied",
                        resource=f"approval:{expired_id}",
                        reason="Approval request expired before consumption.",
                        metadata={
                            "approval_id": expired_id,
                            "action": request.action,
                            "resource": request.resource,
                            "requested_by_person_id": self.requester_person_id,
                        },
                    )
                return False
            consumed_event = await add_audit_event(
                self.session,
                actor_id=self.requester_person_id,
                action="approval.consume",
                decision="allowed",
                resource=f"approval:{approval_id}",
                reason="Approval consumed for exact action and parameters.",
                metadata={
                    "approval_id": approval_id,
                    "action": request.action,
                    "resource": request.resource,
                    "requested_by_person_id": self.requester_person_id,
                },
            )
            await self.session.execute(
                update(Approval)
                .where(Approval.id == approval_id)
                .values(consumed_audit_event_id=consumed_event.id)
            )
        except SQLAlchemyError as exc:
            await self.session.rollback()
            raise RuntimeError("Approval storage is unavailable.") from exc
        return True


async def create_approval(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str,
    resource: str,
    parameters: dict[str, Any] | None,
    reason: str,
    ttl_seconds: int,
    request_id: str | None = None,
    conversation_id: str | None = None,
) -> Approval:
    clean_action = action.strip()
    clean_resource = resource.strip()
    clean_reason = reason.strip()
    if not clean_action or len(clean_action) > 128:
        raise InvalidRequest("Approval action must be between 1 and 128 characters.")
    if not clean_resource or len(clean_resource) > 256:
        raise InvalidRequest("Approval resource must be between 1 and 256 characters.")
    if not clean_reason:
        raise InvalidRequest("An approval reason is required.")
    _reject_secret_string(clean_action)
    _reject_secret_string(clean_resource)
    _reject_secret_string(clean_reason)
    clean_request_id = _clean_identifier(request_id, "request ID", max_length=64) or new_id()
    clean_conversation_id = _clean_identifier(
        conversation_id, "conversation ID", max_length=36
    )
    if ttl_seconds < 1 or ttl_seconds > 86_400:
        raise PolicyUnavailable("Approval expiry configuration is invalid.")
    parameters_json = _canonical_parameters(parameters)
    now = utc_now()
    approval = Approval(
        id=new_id(),
        requested_by_person_id=principal.person_id,
        action=clean_action,
        resource=clean_resource,
        parameters_json=parameters_json,
        reason=clean_reason,
        status="pending",
        created_at=now,
        expires_at=now + timedelta(seconds=ttl_seconds),
        request_id=clean_request_id,
        conversation_id=clean_conversation_id,
    )
    try:
        session.add(approval)
        await session.flush()
        event = await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="approval.request",
            decision="allowed",
            resource=f"approval:{approval.id}",
            reason="Approval requested for a gated action.",
            metadata={
                "approval_id": approval.id,
                "action": clean_action,
                "resource": clean_resource,
                "requested_by_person_id": principal.person_id,
                "request_id": clean_request_id,
                "conversation_id": clean_conversation_id,
            },
        )
        approval.created_audit_event_id = event.id
        await session.commit()
        await session.refresh(approval)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Approval storage is unavailable.") from exc
    return approval


async def list_approvals(
    session: AsyncSession,
    principal: Principal,
    *,
    status_filter: str | None = None,
    conversation_id: str | None = None,
) -> list[Approval]:
    await authorize_approval_management(
        session,
        principal,
        action="approval.list.authorize",
        resource="approvals",
    )
    if status_filter is not None and status_filter not in APPROVAL_STATUSES:
        raise InvalidRequest("Unknown approval status filter.")
    clean_conversation_id = _clean_identifier(
        conversation_id, "conversation ID", max_length=36
    )
    try:
        statement = select(Approval).order_by(Approval.created_at, Approval.id)
        if status_filter is not None:
            statement = statement.where(Approval.status == status_filter)
        if clean_conversation_id is not None:
            statement = statement.where(Approval.conversation_id == clean_conversation_id)
        result = await session.execute(statement)
        return list(result.scalars())
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Approval storage is unavailable.") from exc


async def get_approval(
    session: AsyncSession,
    principal: Principal,
    approval_id: str,
) -> Approval:
    """Inspect one approval. Owners and the original requester may inspect it."""
    try:
        result = await session.execute(
            select(Approval).where(Approval.id == approval_id)
        )
        approval = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Approval storage is unavailable.") from exc
    if approval is None:
        if principal.rank == 0:
            raise ResourceNotFound("Approval request not found.")
        try:
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="approval.inspect.authorize",
                decision="denied",
                resource=f"approval:{approval_id}",
                reason="Approval request is not visible to this principal.",
                metadata={"approval_id": approval_id, "subject_id": principal.subject_id},
            )
            await session.commit()
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise PolicyUnavailable("Approval storage is unavailable.") from exc
        raise PolicyDenied("Approval request is not visible to this principal.")
    if principal.rank == 0:
        await authorize_approval_management(
            session,
            principal,
            action="approval.inspect.authorize",
            resource=f"approval:{approval.id}",
        )
        return approval
    if approval.requested_by_person_id != principal.person_id:
        try:
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="approval.inspect.authorize",
                decision="denied",
                resource=f"approval:{approval.id}",
                reason="Approval request is not visible to this principal.",
                metadata={"approval_id": approval.id, "subject_id": principal.subject_id},
            )
            await session.commit()
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise PolicyUnavailable("Approval storage is unavailable.") from exc
        raise PolicyDenied("Approval request is not visible to this principal.")
    try:
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="approval.inspect.authorize",
            decision="allowed",
            resource=f"approval:{approval.id}",
            reason="Requester inspected their own approval request.",
            metadata={"approval_id": approval.id, "subject_id": principal.subject_id},
        )
        await session.commit()
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Approval storage is unavailable.") from exc
    return approval


async def decide_approval(
    session: AsyncSession,
    principal: Principal,
    *,
    approval_id: str,
    approve: bool,
    reason: str | None = None,
) -> Approval:
    await authorize_approval_management(
        session,
        principal,
        action="approval.decide.authorize",
        resource=f"approval:{approval_id}",
    )
    clean_reason = reason.strip() if reason else None
    if clean_reason:
        _reject_secret_string(clean_reason)
    try:
        result = await session.execute(
            select(Approval).where(Approval.id == approval_id)
        )
        approval = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Approval storage is unavailable.") from exc
    if approval is None:
        raise ResourceNotFound("Approval request not found.")
    if approval.status != "pending":
        raise InvalidRequest("Approval request has already been decided.")
    now = utc_now()
    if _is_expired(approval, now):
        if approval.expired_at is None:
            approval.expired_at = now
            try:
                await session.flush()
                await add_audit_event(
                    session,
                    actor_id=principal.person_id,
                    action="approval.expire",
                    decision="denied",
                    resource=f"approval:{approval.id}",
                    reason="Approval request expired before a decision.",
                    metadata={
                        "approval_id": approval.id,
                        "action": approval.action,
                        "resource": approval.resource,
                        "requested_by_person_id": approval.requested_by_person_id,
                    },
                )
                await session.commit()
            except AuditUnavailable as exc:
                await session.rollback()
                raise PolicyUnavailable(str(exc)) from exc
            except SQLAlchemyError as exc:
                await session.rollback()
                raise PolicyUnavailable("Approval storage is unavailable.") from exc
        raise InvalidRequest("Approval request has expired.")
    if approval.requested_by_person_id == principal.person_id:
        action = "approval.approve" if approve else "approval.deny"
        try:
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action=action,
                decision="denied",
                resource=f"approval:{approval.id}",
                reason="A requester cannot decide their own approval request.",
                metadata={
                    "approval_id": approval.id,
                    "action": approval.action,
                    "resource": approval.resource,
                    "requested_by_person_id": approval.requested_by_person_id,
                },
            )
            await session.commit()
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise PolicyUnavailable("Approval storage is unavailable.") from exc
        raise PolicyDenied("A requester cannot decide their own approval request.")
    approval.status = "approved" if approve else "denied"
    approval.decided_at = now
    approval.decided_by_person_id = principal.person_id
    approval.decision_reason = clean_reason
    action = "approval.approve" if approve else "approval.deny"
    audit_reason = clean_reason or (
        "Owner approved the approval request."
        if approve
        else "Owner denied the approval request."
    )
    try:
        await session.flush()
        event = await add_audit_event(
            session,
            actor_id=principal.person_id,
            action=action,
            decision="allowed",
            resource=f"approval:{approval.id}",
            reason=audit_reason,
            metadata={
                "approval_id": approval.id,
                "action": approval.action,
                "resource": approval.resource,
                "requested_by_person_id": approval.requested_by_person_id,
                "status": approval.status,
            },
        )
        approval.decided_audit_event_id = event.id
        await session.commit()
        await session.refresh(approval)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Approval storage is unavailable.") from exc
    return approval


__all__ = [
    "PersistentApprovalService",
    "approval_parameters",
    "create_approval",
    "decide_approval",
    "get_approval",
    "list_approvals",
]
