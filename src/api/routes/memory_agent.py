from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.db import get_session
from src.api.schemas import (
    MemoryRecordDispute,
    MemoryRecordExportOut,
    MemoryRecordOut,
    MemoryRecordPropose,
    MemoryRecordUpdate,
    PruneCandidateOut,
    PruneOut,
    PruneRequest,
)
from src.api.security import Principal, authenticated_principal
from src.memory.agent import MemoryAgentService, record_to_dict
from src.memory.pruning import MemoryPruningService

router = APIRouter(prefix="/v1/memory/agent", tags=["memory-agent"])
service = MemoryAgentService()
pruning_service = MemoryPruningService()


def _record_out(record: object) -> MemoryRecordOut:
    return MemoryRecordOut(**record_to_dict(record))  # type: ignore[arg-type]


@router.post("/propose", response_model=MemoryRecordOut, status_code=201)
async def propose_memory(
    payload: MemoryRecordPropose,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordOut:
    record = await service.propose(
        session,
        principal,
        payload.conversation_id,
        content=payload.content,
        structured_value=payload.structured_value,
        memory_type=payload.memory_type,
        importance=payload.importance,
        confidence=payload.confidence,
        provenance=payload.provenance,
        claim_status=payload.claim_status,
        source_message_id=payload.source_message_id,
        source_reference=payload.source_reference,
        observed_at=payload.observed_at,
        reason=payload.reason,
    )
    return _record_out(record)


@router.get("/records/{record_id}", response_model=MemoryRecordOut)
async def read_memory_record(
    record_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordOut:
    record = await service.get_record(session, principal, record_id)
    return _record_out(record)


@router.post("/records/{record_id}/commit", response_model=MemoryRecordOut)
async def commit_memory_record(
    record_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordOut:
    record = await service.commit_proposal(session, principal, record_id)
    return _record_out(record)


@router.get("/proposals", response_model=list[MemoryRecordOut])
async def list_proposals(
    conversation_id: str = Query(min_length=1, max_length=36),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MemoryRecordOut]:
    records = await service.list_proposals(session, principal, conversation_id)
    return [_record_out(record) for record in records]


@router.get("/recent", response_model=list[MemoryRecordOut])
async def recent_memory(
    conversation_id: str | None = Query(default=None, min_length=1, max_length=36),
    include_proposed: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MemoryRecordOut]:
    records = await service.recent_records(
        session,
        principal,
        conversation_id=conversation_id,
        include_proposed=include_proposed,
        limit=limit,
    )
    return [_record_out(record) for record in records]


@router.get("/archived", response_model=list[MemoryRecordOut])
async def archived_memory(
    conversation_id: str | None = Query(default=None, min_length=1, max_length=36),
    include_proposed: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MemoryRecordOut]:
    records = await service.archived_records(
        session,
        principal,
        conversation_id=conversation_id,
        include_proposed=include_proposed,
        limit=limit,
    )
    return [_record_out(record) for record in records]


@router.get("/search", response_model=list[MemoryRecordOut])
async def search_memory(
    q: str = Query(min_length=1, max_length=200),
    conversation_id: str | None = Query(default=None, min_length=1, max_length=36),
    include_archived: bool = False,
    include_proposed: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MemoryRecordOut]:
    records = await service.search_records(
        session,
        principal,
        q,
        conversation_id=conversation_id,
        include_archived=include_archived,
        include_proposed=include_proposed,
        limit=limit,
    )
    return [_record_out(record) for record in records]


@router.patch("/records/{record_id}/correct", response_model=MemoryRecordOut)
async def correct_memory_record(
    record_id: str,
    payload: MemoryRecordUpdate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordOut:
    record = await service.correct_record(
        session,
        principal,
        record_id,
        content=payload.content,
        structured_value=payload.structured_value,
        memory_type=payload.memory_type,
        importance=payload.importance,
        confidence=payload.confidence,
        provenance=payload.provenance,
        claim_status=payload.claim_status,
        correction_reference=payload.correction_reference,
        reason=payload.reason,
    )
    return _record_out(record)


@router.post("/records/{record_id}/dispute", response_model=MemoryRecordOut)
async def dispute_memory_record(
    record_id: str,
    payload: MemoryRecordDispute,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordOut:
    record = await service.dispute_record(
        session, principal, record_id, reason=payload.reason
    )
    return _record_out(record)


@router.post("/records/{record_id}/archive", response_model=MemoryRecordOut)
async def archive_memory_record(
    record_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordOut:
    record = await service.archive_record(session, principal, record_id)
    return _record_out(record)


@router.post("/records/{record_id}/restore", response_model=MemoryRecordOut)
async def restore_memory_record(
    record_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordOut:
    record = await service.restore_record(session, principal, record_id)
    return _record_out(record)


@router.delete("/records/{record_id}", status_code=204)
async def delete_memory_record(
    record_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    await service.soft_delete_record(session, principal, record_id)
    return Response(status_code=204)


@router.get("/export", response_model=MemoryRecordExportOut)
async def export_memory_records(
    conversation_id: str = Query(min_length=1, max_length=36),
    include_archived: bool = False,
    include_proposed: bool = False,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MemoryRecordExportOut:
    result = await service.export_records(
        session,
        principal,
        conversation_id,
        include_archived=include_archived,
        include_proposed=include_proposed,
    )
    return MemoryRecordExportOut(
        conversation_id=result["conversation_id"],
        record_count=result["record_count"],
        records=[MemoryRecordOut(**item) for item in result["records"]],
    )


@router.get("/prune/preview", response_model=PruneOut)
async def preview_prune(
    conversation_id: str = Query(min_length=1, max_length=36),
    owner_person_id: str | None = Query(default=None, min_length=1, max_length=36),
    older_than_days: int = Query(default=30, ge=1, le=3650),
    max_importance: int = Query(default=1, ge=0, le=3),
    max_records: int = Query(default=100, ge=1, le=200),
    time_limit_ms: int = Query(default=2000, ge=50, le=10_000),
    operation: str = Query(default="suggest", pattern="^(suggest|archive|delete)$"),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PruneOut:
    result = await pruning_service.run(
        session,
        principal,
        conversation_id=conversation_id,
        owner_person_id=owner_person_id,
        older_than_days=older_than_days,
        max_importance=max_importance,
        max_records=max_records,
        time_limit_ms=time_limit_ms,
        operation=operation,
        dry_run=True,
        reason="Pruning preview requested.",
    )
    return PruneOut(
        **{
            **result,
            "candidates": [
                PruneCandidateOut(**item) for item in result["candidates"]
            ],
        }
    )


@router.post("/prune", response_model=PruneOut)
async def prune_memory(
    payload: PruneRequest,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PruneOut:
    result = await pruning_service.run(
        session,
        principal,
        conversation_id=payload.conversation_id,
        owner_person_id=payload.owner_person_id,
        older_than_days=payload.older_than_days,
        max_importance=payload.max_importance,
        max_records=payload.max_records,
        time_limit_ms=payload.time_limit_ms,
        operation=payload.operation,
        dry_run=payload.dry_run,
        reason=payload.reason,
    )
    return PruneOut(
        **{
            **result,
            "candidates": [
                PruneCandidateOut(**item) for item in result["candidates"]
            ],
        }
    )
