"""Persistent approval requests and exact-match approval consumption."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, add_audit_event
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.models import Approval, new_id, utc_now
from src.api.policy import (
    ApprovalRequest,
    PolicyUnavailable,
    authorize_approval_management,
)
from src.api.security import Principal

APPROVAL_STATUSES = frozenset({"pending", "approved", "denied"})


def _canonical_parameters(parameters: dict[str, Any] | None) -> str:
    try:
        return json.dumps(dict(parameters or {}), sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("Approval parameters must be JSON serializable.") from exc


def approval_parameters(approval: Approval) -> dict[str, Any]:
    try:
        decoded = json.loads(approval.parameters_json or "{}")
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


class PersistentApprovalService:
    """ApprovalService that consumes one exact, unexpired approved request."""

    def __init__(self, session: AsyncSession, requester_person_id: str) -> None:
        self.session = session
        self.requester_person_id = requester_person_id

    async def approve(self, request: ApprovalRequest) -> bool:
        parameters_json = _canonical_parameters(dict(request.parameters))
        now = utc_now()
        try:
            result = await self.session.execute(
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
            approval_id = result.scalar_one_or_none()
            if approval_id is None:
                return False
            consumed = await self.session.execute(
                update(Approval)
                .where(
                    Approval.id == approval_id,
                    Approval.status == "approved",
                    Approval.consumed_at.is_(None),
                    Approval.expires_at > now,
                )
                .values(consumed_at=now)
            )
            if consumed.rowcount != 1:
                return False
            await add_audit_event(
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
    )
    try:
        session.add(approval)
        await session.flush()
        await add_audit_event(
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
            },
        )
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
) -> list[Approval]:
    await authorize_approval_management(
        session,
        principal,
        action="approval.list.authorize",
        resource="approvals",
    )
    if status_filter is not None and status_filter not in APPROVAL_STATUSES:
        raise InvalidRequest("Unknown approval status filter.")
    try:
        statement = select(Approval).order_by(Approval.created_at, Approval.id)
        if status_filter is not None:
            statement = statement.where(Approval.status == status_filter)
        result = await session.execute(statement)
        return list(result.scalars())
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Approval storage is unavailable.") from exc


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
    approval.status = "approved" if approve else "denied"
    approval.decided_at = utc_now()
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
        await add_audit_event(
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
    "list_approvals",
]
