from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import approvals as approvals_service
from src.api.actions import (
    ACTION_SPECS,
    authorize_registered_action,
    side_effects_for_action,
)
from src.api.approvals import PersistentApprovalService, approval_parameters
from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.errors import InvalidRequest
from src.api.models import Approval
from src.api.schemas import (
    ActionAuthorize,
    ActionAuthorizedOut,
    ActionSpecOut,
    ApprovalCreate,
    ApprovalDecision,
    ApprovalOut,
)
from src.api.security import Principal, authenticated_principal

router = APIRouter(prefix="/v1", tags=["approvals"])

PARAMETER_FIELDS = (
    "target",
    "channel",
    "recipient",
    "command_hash",
    "content_hash",
    "path",
)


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
        request_id=approval.request_id,
        conversation_id=approval.conversation_id,
        created_audit_event_id=approval.created_audit_event_id,
        decided_audit_event_id=approval.decided_audit_event_id,
        consumed_audit_event_id=approval.consumed_audit_event_id,
        side_effects=side_effects_for_action(approval.action),
    )


@router.get("/actions", response_model=list[ActionSpecOut])
async def list_actions(
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
) -> list[ActionSpecOut]:
    return [
        ActionSpecOut(
            action=spec.name,
            capability=spec.capability.value,
            required_parameters=list(spec.required_parameters),
            approval_required=spec.approval_required,
            side_effects=spec.side_effects,
        )
        for spec in ACTION_SPECS.values()
    ]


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
        request_id=payload.request_id,
        conversation_id=payload.conversation_id,
    )
    return approval_payload(approval)


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(
    status: str | None = Query(default=None),
    conversation_id: str | None = Query(default=None, max_length=36),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ApprovalOut]:
    items = await approvals_service.list_approvals(
        session,
        principal,
        status_filter=status,
        conversation_id=conversation_id,
    )
    return [approval_payload(item) for item in items]


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
async def inspect_approval(
    approval_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ApprovalOut:
    approval = await approvals_service.get_approval(session, principal, approval_id)
    return approval_payload(approval)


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
    if payload.action is not None and payload.kind is not None:
        raise InvalidRequest("Send either an action or a legacy kind, not both.")
    if payload.action is not None:
        action_name = payload.action
    elif payload.kind == "terminal":
        action_name = "terminal.execute"
    elif payload.kind == "external_message":
        action_name = "external_message.send"
    else:
        raise InvalidRequest("An action type is required.")
    raw_parameters = {
        name: getattr(payload, name)
        for name in PARAMETER_FIELDS
        if getattr(payload, name) is not None
    }
    approval_service = PersistentApprovalService(session, principal.person_id)
    authorized = await authorize_registered_action(
        session,
        principal,
        action_name,
        raw_parameters,
        approval_service=approval_service,
    )
    return ActionAuthorizedOut(
        authorized=True,
        action=authorized.action,
        resource=authorized.resource,
    )
