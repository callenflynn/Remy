from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, add_audit_event
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.models import Conversation, Message, new_id, utc_now
from src.api.policy import (
    PolicyUnavailable,
    authorize_memory_collection,
    authorize_memory_read,
    authorize_memory_write,
)
from src.api.security import Principal


class MemoryUnavailable(RuntimeError):
    """Raised when memory storage fails; retrieval never falls back to open reads."""


class MemoryNotFound(ResourceNotFound):
    pass


VALID_MEMORY_ROLES = frozenset({"user", "assistant", "system"})
VALID_PROVENANCE = frozenset({"stated", "inferred", "disputed", "imported"})


class MemoryService:
    """Authorized persistence and retrieval boundary for conversations and messages."""

    async def _load_conversation(
        self, session: AsyncSession, conversation_id: str
    ) -> Conversation:
        try:
            result = await session.execute(
                select(Conversation).where(Conversation.id == conversation_id)
            )
            conversation = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if conversation is None:
            raise MemoryNotFound("Conversation not found.")
        return conversation

    async def _load_messages(
        self, session: AsyncSession, conversation_id: str
    ) -> list[Message]:
        try:
            result = await session.execute(
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at, Message.id)
            )
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc

    async def create_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        title: str = "New conversation",
    ) -> Conversation:
        await authorize_memory_write(
            session,
            principal,
            person_id=principal.person_id,
            action="memory.create",
        )
        clean_title = title.strip() if isinstance(title, str) else ""
        if not clean_title or len(clean_title) > 200:
            raise InvalidRequest(
                "Conversation title must be between 1 and 200 characters."
            )
        now = utc_now()
        conversation = Conversation(
            id=new_id(),
            owner_person_id=principal.person_id,
            title=clean_title,
            created_at=now,
            updated_at=now,
        )
        try:
            session.add(conversation)
            await session.flush()
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="memory.conversation.create",
                decision="allowed",
                resource=f"conversation:{conversation.id}",
                reason="Authorized conversation creation.",
                metadata={
                    "conversation_id": conversation.id,
                    "owner_person_id": conversation.owner_person_id,
                    "actor_person_id": principal.person_id,
                },
            )
            await session.commit()
            await session.refresh(conversation)
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        return conversation

    async def append_message(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        *,
        role: str,
        content: str,
        provenance: str = "stated",
        source: str = "chat",
    ) -> Message:
        normalized_role = (
            role if isinstance(role, str) and role in VALID_MEMORY_ROLES else None
        )
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            message_role=normalized_role,
            action="memory.write",
        )
        if normalized_role is None:
            raise InvalidRequest("Memory message role is invalid.")
        if (
            not isinstance(content, str)
            or not content.strip()
            or len(content) > 100_000
        ):
            raise InvalidRequest(
                "Memory message content must be between 1 and 100000 characters."
            )
        if not isinstance(provenance, str) or provenance not in VALID_PROVENANCE:
            raise InvalidRequest("Memory provenance is invalid.")
        clean_source = source.strip() if isinstance(source, str) else ""
        if not clean_source or len(clean_source) > 64:
            raise InvalidRequest(
                "Memory source must be between 1 and 64 characters."
            )
        await self._load_conversation(session, conversation_id)
        now = utc_now()
        message = Message(
            id=new_id(),
            conversation_id=conversation_id,
            actor_person_id=principal.person_id,
            role=normalized_role,
            content=content,
            provenance=provenance,
            source=clean_source,
            observed_at=now,
            created_at=now,
        )
        try:
            session.add(message)
            await session.flush()
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="memory.message.append",
                decision="allowed",
                resource=f"message:{message.id}",
                reason="Authorized message append.",
                metadata={
                    "message_id": message.id,
                    "conversation_id": message.conversation_id,
                    "actor_person_id": message.actor_person_id,
                    "role": message.role,
                    "provenance": message.provenance,
                    "source": message.source,
                },
            )
            await session.commit()
            await session.refresh(message)
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        return message

    async def get_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        *,
        action: str = "memory.read",
    ) -> Conversation:
        await authorize_memory_read(session, principal, conversation_id, action=action)
        return await self._load_conversation(session, conversation_id)

    async def list_messages(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
    ) -> list[Message]:
        await authorize_memory_read(session, principal, conversation_id)
        await self._load_conversation(session, conversation_id)
        return await self._load_messages(session, conversation_id)

    async def list_conversations(
        self, session: AsyncSession, principal: Principal
    ) -> list[Conversation]:
        scopes = await authorize_memory_collection(
            session,
            principal,
            action="memory.list",
            resource="memory:list",
        )
        try:
            statement = select(Conversation).order_by(Conversation.created_at, Conversation.id)
            if scopes is not None:
                ids = [
                    scope.removeprefix("conversation:")
                    for scope in scopes
                    if scope.startswith("conversation:")
                ]
                if not ids:
                    return []
                statement = statement.where(Conversation.id.in_(ids))
            result = await session.execute(statement)
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc

    async def search_messages(
        self,
        session: AsyncSession,
        principal: Principal,
        query: str,
        *,
        conversation_id: str | None = None,
    ) -> list[Message]:
        query_text = query.strip()
        allowed_ids: list[str] | None
        if conversation_id is not None:
            await authorize_memory_read(
                session, principal, conversation_id, action="memory.search"
            )
            await self._load_conversation(session, conversation_id)
            allowed_ids = [conversation_id]
        else:
            scopes = await authorize_memory_collection(
                session,
                principal,
                action="memory.search",
                resource="memory:search",
            )
            if scopes is None:
                allowed_ids = None
            else:
                allowed_ids = [
                    scope.removeprefix("conversation:")
                    for scope in scopes
                    if scope.startswith("conversation:")
                ]
                if not allowed_ids:
                    return []
        if not query_text:
            return []
        try:
            statement = (
                select(Message)
                .where(Message.content.contains(query_text, autoescape=True))
                .order_by(Message.created_at, Message.id)
            )
            if allowed_ids is not None:
                statement = statement.where(Message.conversation_id.in_(allowed_ids))
            result = await session.execute(statement)
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc

    async def summarize_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
    ) -> dict[str, object]:
        await authorize_memory_read(
            session, principal, conversation_id, action="memory.summary"
        )
        conversation = await self._load_conversation(session, conversation_id)
        messages = await self._load_messages(session, conversation_id)
        lines = [f"{message.role}: {message.content}" for message in messages]
        summary = "\n".join(lines)
        if len(summary) > 4000:
            summary = summary[:3997] + "..."
        return {
            "conversation_id": conversation.id,
            "message_count": len(messages),
            "summary": summary,
        }

    async def export_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
    ) -> dict[str, object]:
        await authorize_memory_read(
            session, principal, conversation_id, action="memory.export"
        )
        conversation = await self._load_conversation(session, conversation_id)
        messages = await self._load_messages(session, conversation_id)
        return {"conversation": conversation, "messages": messages}
