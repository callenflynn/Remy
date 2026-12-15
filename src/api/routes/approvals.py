from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import approvals as approvals_service
from src.api.approvals import PersistentApprovalService, approval_parameters
from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.errors import InvalidRequest
from src.api.models import Approval
from src.api.policy import (
    authorize_external_message,
    authorize_terminal_use,
)
from src.api.schemas import (
    ActionAuthorize,
    ActionAuthorizedOut,
    ApprovalCreate,
    ApprovalDecision,
    ApprovalOut,
)
from src.api.security import Principal, authenticated_principal

router = APIRouter(prefix="/v1", tags=["approvals"])


def approval_payload(approval: Approval) -> ApprovalOut:
    return ApprovalOut(
        id=approval.id,
        requested_by_person_id=approval.requested_by_person_id,
        action=approval.action,
        resource=approval.resource,
        parameters=approval_parameters(approval),
        reason=approval.reason,
        status=approval.status,
        created_at=approval.created_at,
        expires_at=approval.expires_at,
        expired_at=approval.expired_at,
        decided_at=approval.decided_at,
        decided_by_person_id=approval.decided_by_person_id,
        decision_reason=approval.decision_reason,
        consumed_at=approval.consumed_at,
    )


def _require_exact_value(value: str | None, label: str) -> str:
    if value is None or not value.strip():
        raise InvalidRequest(f"A {label} is required.")
    if value != value.strip():
        raise InvalidRequest(f"The {label} must not have leading or trailing spaces.")
    if len(value) > 256 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise InvalidRequest(f"The {label} is invalid.")
    return value


def _require_exact_hash(value: str | None, label: str) -> str:
    clean = _require_exact_value(value, label)
    if len(clean) > 128 or any(char.isspace() for char in clean):
        raise InvalidRequest(f"The {label} is invalid.")
    return clean


@router.post("/approvals", response_model=ApprovalOut, status_code=201)
async def request_approval(
    payload: ApprovalCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ApprovalOut:
    approval = await approvals_service.create_approval(
        session,
        principal,
        action=payload.action,
        resource=payload.resource,
        parameters=payload.parameters,
        reason=payload.reason,
        ttl_seconds=settings.approval_ttl_seconds,
    )
    return approval_payload(approval)


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(
    status: str | None = Query(default=None),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ApprovalOut]:
    items = await approvals_service.list_approvals(
        session, principal, status_filter=status
    )
    return [approval_payload(item) for item in items]


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalOut)
async def approve_request(
    approval_id: str,
    payload: ApprovalDecision | None = None,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ApprovalOut:
    approval = await approvals_service.decide_approval(
        session,
        principal,
        approval_id=approval_id,
        approve=True,
        reason=payload.reason if payload else None,
    )
    return approval_payload(approval)


@router.post("/approvals/{approval_id}/deny", response_model=ApprovalOut)
async def deny_request(
    approval_id: str,
    payload: ApprovalDecision | None = None,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ApprovalOut:
    approval = await approvals_service.decide_approval(
        session,
        principal,
        approval_id=approval_id,
        approve=False,
        reason=payload.reason if payload else None,
    )
    return approval_payload(approval)


@router.post("/actions/authorize", response_model=ActionAuthorizedOut)
async def authorize_action(
    payload: ActionAuthorize,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ActionAuthorizedOut:
    approval_service = PersistentApprovalService(session, principal.person_id)
    if payload.kind == "terminal":
        target = _require_exact_value(payload.target, "terminal target")
        command_hash = _require_exact_hash(
            payload.command_hash, "terminal command hash"
        )
        await authorize_terminal_use(
            session,
            principal,
            target,
            approval=approval_service,
            command_hash=command_hash,
        )
        return ActionAuthorizedOut(
            authorized=True,
            action="terminal.execute",
            resource=f"terminal:{target}",
        )

    channel = _require_exact_value(payload.channel, "external-message channel")
    recipient = _require_exact_value(payload.recipient, "external-message recipient")
    content_hash = _require_exact_hash(
        payload.content_hash, "external-message content hash"
    )
    await authorize_external_message(
        session,
        principal,
        channel=channel,
        recipient=recipient,
        content_hash=content_hash,
        approval=approval_service,
    )
    return ActionAuthorizedOut(
        authorized=True,
        action="external_message.send",
        resource=f"message:{channel}:{recipient}",
    )
