from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.db import get_session
from src.api.schemas import (
    ConversationCreate,
    ConversationOut,
    ExportOut,
    MemoryMessageCreate,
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
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ConversationOut]:
    conversations = await service.list_conversations(session, principal)
    return [ConversationOut.model_validate(item) for item in conversations]


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conversation_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MessageOut]:
    messages = await service.list_messages(session, principal, conversation_id)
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
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ExportOut:
    result = await service.export_conversation(session, principal, conversation_id)
    return ExportOut(
        conversation=ConversationOut.model_validate(result["conversation"]),
        messages=[MessageOut.model_validate(item) for item in result["messages"]],
    )


@router.get("/search", response_model=list[MessageOut])
async def search_messages(
    q: str = Query(min_length=1),
    conversation_id: str | None = None,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[MessageOut]:
    messages = await service.search_messages(
        session, principal, q, conversation_id=conversation_id
    )
    return [MessageOut.model_validate(item) for item in messages]
