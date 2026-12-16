from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.db import get_session
from src.api.schemas import (
    ConversationCreate,
    ConversationOut,
    ConversationShareCreate,
    ConversationShareOut,
    ConversationShareRevoke,
    ConversationUpdate,
    ExportOut,
    MemoryMessageCreate,
    MemoryMessageUpdate,
    MessageOut,
    SummaryOut,
)
from src.api.security import Principal, authenticated_principal
from src.memory.service import MemoryService

router = APIRouter(prefix="/v1/memory", tags=["memory"])
service = MemoryService()


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def create_conversation(
    payload: ConversationCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ConversationOut:
    conversation = await service.create_conversation(session, principal, title=payload.title)
    return ConversationOut.model_validate(conversation)


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(
    include_archived: bool = False,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ConversationOut]:
    conversations = await service.list_conversations(
        session, principal, include_archived=include_archived
    )
    return [ConversationOut.model_validate(item) for item in conversations]


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def rename_conversation(
    conversation_id: str,
    payload: ConversationUpdate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ConversationOut:
    conversation = await service.rename_conversation(
        session, principal, conversation_id, payload.title
    )
    return ConversationOut.model_validate(conversation)


@router.post("/conversations/{conversation_id}/archive", response_model=ConversationOut)
async def archive_conversation(
    conversation_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ConversationOut:
    conversation = await service.archive_conversation(
        session, principal, conversation_id
    )
    return ConversationOut.model_validate(conversation)


@router.post("/conversations/{conversation_id}/restore", response_model=ConversationOut)
async def restore_conversation(
    conversation_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ConversationOut:
    conversation = await service.restore_conversation(
        session, principal, conversation_id
    )
    return ConversationOut.model_validate(conversation)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    await service.delete_conversation(session, principal, conversation_id)
    return Response(status_code=204)


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conversation_id: str,
    include_archived: bool = False,
    include_proposed: bool = False,
    memory_type: str | None = None,
    min_importance: int | None = Query(default=None, ge=0, le=3),
    min_confidence: float | None = Query(default=None, ge=0.0, le=1.0),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MessageOut]:
    messages = await service.list_messages(
        session,
        principal,
        conversation_id,
        include_archived=include_archived,
        include_proposed=include_proposed,
        memory_type=memory_type,
        min_importance=min_importance,
        min_confidence=min_confidence,
    )
    return [MessageOut.model_validate(item) for item in messages]


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageOut,
    status_code=201,
)
async def append_message(
    conversation_id: str,
    payload: MemoryMessageCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.append_message(
        session,
        principal,
        conversation_id,
        role=payload.role,
        content=payload.content,
        provenance=payload.provenance,
        source=payload.source,
    )
    return MessageOut.model_validate(message)


@router.patch(
    "/conversations/{conversation_id}/messages/{message_id}",
    response_model=MessageOut,
)
async def correct_message(
    conversation_id: str,
    message_id: str,
    payload: MemoryMessageUpdate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.correct_message(
        session,
        principal,
        conversation_id,
        message_id,
        content=payload.content,
        provenance=payload.provenance,
        source=payload.source,
        memory_type=payload.memory_type,
        importance=payload.importance,
        confidence=payload.confidence,
        retention_review_at=payload.retention_review_at,
        clear_retention_review=payload.clear_retention_review,
    )
    return MessageOut.model_validate(message)


@router.delete(
    "/conversations/{conversation_id}/messages/{message_id}",
    status_code=204,
)
async def delete_message(
    conversation_id: str,
    message_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    await service.delete_message(
        session, principal, conversation_id, message_id
    )
    return Response(status_code=204)


@router.post(
    "/conversations/{conversation_id}/messages/{message_id}/archive",
    response_model=MessageOut,
)
async def archive_message(
    conversation_id: str,
    message_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.archive_message(
        session, principal, conversation_id, message_id
    )
    return MessageOut.model_validate(message)


@router.post(
    "/conversations/{conversation_id}/messages/{message_id}/restore",
    response_model=MessageOut,
)
async def restore_message(
    conversation_id: str,
    message_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MessageOut:
    message = await service.restore_message(
        session, principal, conversation_id, message_id
    )
    return MessageOut.model_validate(message)


@router.post(
    "/conversations/{conversation_id}/shares",
    response_model=ConversationShareOut,
    status_code=201,
)
async def share_conversation(
    conversation_id: str,
    payload: ConversationShareCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ConversationShareOut:
    share = await service.share_conversation(
        session,
        principal,
        conversation_id,
        access_level=payload.access_level,
        reason=payload.reason,
        recipient_person_id=payload.recipient_person_id,
        expires_in_seconds=payload.expires_in_seconds,
    )
    return ConversationShareOut.model_validate(share)


@router.post(
    "/conversations/{conversation_id}/shares/{share_id}/revoke",
    response_model=ConversationShareOut,
)
async def revoke_conversation_share(
    conversation_id: str,
    share_id: str,
    payload: ConversationShareRevoke,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ConversationShareOut:
    share = await service.revoke_conversation_share(
        session,
        principal,
        conversation_id,
        share_id,
        reason=payload.reason,
    )
    return ConversationShareOut.model_validate(share)


@router.get("/conversations/{conversation_id}/summary", response_model=SummaryOut)
async def summarize_conversation(
    conversation_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> SummaryOut:
    summary = await service.summarize_conversation(session, principal, conversation_id)
    return SummaryOut(**summary)


@router.get("/conversations/{conversation_id}/export", response_model=ExportOut)
async def export_conversation(
    conversation_id: str,
    include_archived: bool = False,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ExportOut:
    result = await service.export_conversation(
        session, principal, conversation_id, include_archived=include_archived
    )
    return ExportOut(
        conversation=ConversationOut.model_validate(result["conversation"]),
        messages=[MessageOut.model_validate(item) for item in result["messages"]],
    )


@router.get("/search", response_model=list[MessageOut])
async def search_messages(
    q: str = Query(min_length=1),
    conversation_id: str | None = None,
    include_archived: bool = False,
    include_proposed: bool = False,
    memory_type: str | None = None,
    min_importance: int | None = Query(default=None, ge=0, le=3),
    min_confidence: float | None = Query(default=None, ge=0.0, le=1.0),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MessageOut]:
    messages = await service.search_messages(
        session,
        principal,
        q,
        conversation_id=conversation_id,
        include_archived=include_archived,
        include_proposed=include_proposed,
        memory_type=memory_type,
        min_importance=min_importance,
        min_confidence=min_confidence,
    )
    return [MessageOut.model_validate(item) for item in messages]
