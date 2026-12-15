from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.db import get_session
from src.api.schemas import (
    MemoryDisputeCreate,
    MemoryProposalCreate,
    MemoryProposalDecision,
    MessageOut,
    PruneCandidateOut,
    PruneOut,
    PruneRequest,
)
from src.api.security import Principal, authenticated_principal
from src.memory.agent import MemoryAgentService

router = APIRouter(prefix="/v1/memory/agent", tags=["memory-agent"])
service = MemoryAgentService()


@router.post("/propose", response_model=MessageOut, status_code=201)
async def propose_memory(
    payload: MemoryProposalCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.propose(
        session,
        principal,
        payload.conversation_id,
        content=payload.content,
        memory_type=payload.memory_type,
        importance=payload.importance,
        confidence=payload.confidence,
        source=payload.source,
    )
    return MessageOut.model_validate(message)


@router.get("/proposals", response_model=list[MessageOut])
async def list_proposals(
    conversation_id: str = Query(min_length=1, max_length=36),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MessageOut]:
    messages = await service.list_proposals(session, principal, conversation_id)
    return [MessageOut.model_validate(message) for message in messages]


@router.post(
    "/conversations/{conversation_id}/proposals/{message_id}/commit",
    response_model=MessageOut,
)
async def commit_proposal(
    conversation_id: str,
    message_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.commit_proposal(
        session, principal, conversation_id, message_id
    )
    return MessageOut.model_validate(message)


@router.post(
    "/conversations/{conversation_id}/proposals/{message_id}/reject",
    response_model=MessageOut,
)
async def reject_proposal(
    conversation_id: str,
    message_id: str,
    payload: MemoryProposalDecision,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.reject_proposal(
        session,
        principal,
        conversation_id,
        message_id,
        reason=payload.reason,
    )
    return MessageOut.model_validate(message)


@router.post("/dispute", response_model=MessageOut)
async def dispute_memory(
    payload: MemoryDisputeCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.dispute(
        session,
        principal,
        payload.conversation_id,
        payload.message_id,
        reason=payload.reason,
    )
    return MessageOut.model_validate(message)


@router.get("/search", response_model=list[MessageOut])
async def search_memory(
    q: str = Query(min_length=1),
    conversation_id: str | None = Query(default=None, min_length=1, max_length=36),
    include_archived: bool = False,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MessageOut]:
    messages = await service.search(
        session,
        principal,
        q,
        conversation_id=conversation_id,
        include_archived=include_archived,
    )
    return [MessageOut.model_validate(message) for message in messages]


@router.get("/prune/preview", response_model=PruneOut)
async def preview_prune(
    conversation_id: str = Query(min_length=1, max_length=36),
    older_than_days: int = Query(default=30, ge=1, le=3650),
    max_importance: int = Query(default=1, ge=0, le=3),
    limit: int = Query(default=100, ge=1, le=200),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PruneOut:
    result = await service.prune_preview(
        session,
        principal,
        conversation_id,
        older_than_days=older_than_days,
        max_importance=max_importance,
        limit=limit,
    )
    return PruneOut(
        **{**result, "candidates": [PruneCandidateOut(**item) for item in result["candidates"]]}
    )


@router.post("/prune", response_model=PruneOut)
async def prune_memory(
    payload: PruneRequest,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PruneOut:
    result = await service.prune(
        session,
        principal,
        payload.conversation_id,
        older_than_days=payload.older_than_days,
        max_importance=payload.max_importance,
        limit=payload.limit,
        dry_run=payload.dry_run,
        reason=payload.reason,
    )
    candidates = result.get("candidates")
    return PruneOut(
        **{
            **result,
            "candidates": (
                [PruneCandidateOut(**item) for item in candidates]
                if candidates is not None
                else None
            ),
        }
    )
