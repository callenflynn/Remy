import hashlib
import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, add_audit_event
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.models import (
    Conversation,
    ConversationShare,
    Message,
    Person,
    new_id,
    utc_now,
)
from src.api.policy import (
    PolicyUnavailable,
    authorize_memory_collection,
    authorize_memory_read,
    authorize_memory_write,
)
from src.api.security import Principal, TrustRank


class MemoryUnavailable(RuntimeError):
    """Raised when memory storage fails; retrieval never falls back to open reads."""


class MemoryNotFound(ResourceNotFound):
    pass


VALID_MEMORY_ROLES = frozenset({"user", "assistant", "system"})
VALID_PROVENANCE = frozenset({"stated", "inferred", "disputed", "imported"})
VALID_MEMORY_TYPES = frozenset({"fact", "preference", "event", "note", "summary"})
VALID_SHARE_ACCESS = frozenset({"read", "write"})


def _clean_title(title: str) -> str:
    clean = title.strip() if isinstance(title, str) else ""
    if not clean or len(clean) > 200:
        raise InvalidRequest("Conversation title must be between 1 and 200 characters.")
    return clean


def _normalize_role(role: str) -> str:
    if not isinstance(role, str) or role not in VALID_MEMORY_ROLES:
        raise InvalidRequest("Memory message role is invalid.")
    return role


def _validate_content(content: str) -> str:
    if not isinstance(content, str) or not content.strip() or len(content) > 100_000:
        raise InvalidRequest(
            "Memory message content must be between 1 and 100000 characters."
        )
    return content


def _validate_provenance(provenance: str) -> str:
    if not isinstance(provenance, str) or provenance not in VALID_PROVENANCE:
        raise InvalidRequest("Memory provenance is invalid.")
    return provenance


def _clean_source(source: str) -> str:
    clean = source.strip() if isinstance(source, str) else ""
    if not clean or len(clean) > 64:
        raise InvalidRequest("Memory source must be between 1 and 64 characters.")
    return clean


def _validate_memory_type(memory_type: str) -> str:
    if not isinstance(memory_type, str) or memory_type not in VALID_MEMORY_TYPES:
        raise InvalidRequest("Memory type is invalid.")
    return memory_type


def _validate_importance(importance: int) -> int:
    if (
        isinstance(importance, bool)
        or not isinstance(importance, int)
        or not 0 <= importance <= 3
    ):
        raise InvalidRequest("Memory importance must be an integer from 0 to 3.")
    return importance


def _validate_confidence(confidence: float) -> float:
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise InvalidRequest("Memory confidence must be a finite number from 0 to 1.")
    value = float(confidence)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise InvalidRequest("Memory confidence must be a finite number from 0 to 1.")
    return value


def _validate_review_timestamp(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise InvalidRequest("Retention review time must be a timestamp.")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _memory_metadata_filters(
    *,
    include_proposed: bool,
    memory_type: str | None,
    min_importance: int | None,
    min_confidence: float | None,
) -> list[object]:
    conditions: list[object] = []
    if not include_proposed:
        conditions.append(Message.review_state == "committed")
    if memory_type is not None:
        conditions.append(Message.memory_type == _validate_memory_type(memory_type))
    if min_importance is not None:
        conditions.append(Message.importance >= _validate_importance(min_importance))
    if min_confidence is not None:
        conditions.append(Message.confidence >= _validate_confidence(min_confidence))
    return conditions


def _content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class MemoryService:
    """Authorized persistence and retrieval boundary for conversations and messages."""

    async def _load_conversation(
        self, session: AsyncSession, conversation_id: str
    ) -> Conversation:
        try:
            result = await session.execute(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            conversation = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if conversation is None:
            raise MemoryNotFound("Conversation not found.")
        return conversation

    async def _load_message(
        self, session: AsyncSession, conversation_id: str, message_id: str
    ) -> Message:
        try:
            result = await session.execute(
                select(Message).where(
                    Message.id == message_id,
                    Message.conversation_id == conversation_id,
                    Message.deleted_at.is_(None),
                )
            )
            message = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if message is None:
            raise MemoryNotFound("Message not found.")
        return message

    async def _load_messages(
        self,
        session: AsyncSession,
        conversation_id: str,
        *,
        include_archived: bool = False,
        include_proposed: bool = False,
        memory_type: str | None = None,
        min_importance: int | None = None,
        min_confidence: float | None = None,
    ) -> list[Message]:
        metadata_filters = _memory_metadata_filters(
            include_proposed=include_proposed,
            memory_type=memory_type,
            min_importance=min_importance,
            min_confidence=min_confidence,
        )
        try:
            statement = (
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.deleted_at.is_(None),
                    *metadata_filters,
                )
                .order_by(Message.created_at, Message.id)
            )
            if not include_archived:
                statement = statement.where(Message.archived_at.is_(None))
            result = await session.execute(statement)
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc

    async def _commit_message_mutation(
        self,
        session: AsyncSession,
        principal: Principal,
        message: Message,
        *,
        action: str,
        reason: str,
        metadata: dict[str, object],
    ) -> Message:
        try:
            await session.flush()
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action=action,
                decision="allowed",
                resource=f"message:{message.id}",
                reason=reason,
                metadata=metadata,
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
        clean_title = _clean_title(title)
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
        validated_content = _validate_content(content)
        validated_provenance = _validate_provenance(provenance)
        clean_source = _clean_source(source)
        await self._load_conversation(session, conversation_id)
        now = utc_now()
        message = Message(
            id=new_id(),
            conversation_id=conversation_id,
            actor_person_id=principal.person_id,
            role=normalized_role,
            content=validated_content,
            provenance=validated_provenance,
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

    async def correct_message(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        message_id: str,
        *,
        content: str | None = None,
        provenance: str | None = None,
        source: str | None = None,
        memory_type: str | None = None,
        importance: int | None = None,
        confidence: float | None = None,
        retention_review_at: datetime | None = None,
        clear_retention_review: bool = False,
    ) -> Message:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            message_id=message_id,
            action="memory.correct",
        )
        if (
            content is None
            and provenance is None
            and source is None
            and memory_type is None
            and importance is None
            and confidence is None
            and retention_review_at is None
            and not clear_retention_review
        ):
            raise InvalidRequest("No message changes were supplied.")
        if retention_review_at is not None and clear_retention_review:
            raise InvalidRequest(
                "Set a retention review time or clear it, not both."
            )
        changed: list[str] = []
        new_content = _validate_content(content) if content is not None else None
        new_provenance = (
            _validate_provenance(provenance) if provenance is not None else None
        )
        new_source = _clean_source(source) if source is not None else None
        new_memory_type = (
            _validate_memory_type(memory_type) if memory_type is not None else None
        )
        new_importance = (
            _validate_importance(importance) if importance is not None else None
        )
        new_confidence = (
            _validate_confidence(confidence) if confidence is not None else None
        )
        new_retention_review_at = (
            _validate_review_timestamp(retention_review_at)
            if retention_review_at is not None
            else None
        )
        message = await self._load_message(session, conversation_id, message_id)
        previous_provenance = message.provenance
        previous_source = message.source
        previous_memory_type = message.memory_type
        previous_importance = message.importance
        previous_confidence = message.confidence
        previous_content_hash = _content_sha256(message.content)
        if new_content is not None:
            message.content = new_content
            changed.append("content")
        if new_provenance is not None:
            message.provenance = new_provenance
            changed.append("provenance")
        if new_source is not None:
            message.source = new_source
            changed.append("source")
        if new_memory_type is not None:
            message.memory_type = new_memory_type
            changed.append("memory_type")
        if new_importance is not None:
            message.importance = new_importance
            changed.append("importance")
        if new_confidence is not None:
            message.confidence = new_confidence
            changed.append("confidence")
        if new_retention_review_at is not None:
            message.retention_review_at = new_retention_review_at
            changed.append("retention_review_at")
        if clear_retention_review:
            message.retention_review_at = None
            changed.append("clear_retention_review")
        message.edited_at = utc_now()
        return await self._commit_message_mutation(
            session,
            principal,
            message,
            action="memory.message.correct",
            reason="Authorized memory message correction.",
            metadata={
                "message_id": message.id,
                "conversation_id": message.conversation_id,
                "actor_person_id": principal.person_id,
                "changed": changed,
                "previous_provenance": previous_provenance,
                "previous_source": previous_source,
                "previous_memory_type": previous_memory_type,
                "previous_importance": previous_importance,
                "previous_confidence": previous_confidence,
                "provenance": message.provenance,
                "source": message.source,
                "memory_type": message.memory_type,
                "importance": message.importance,
                "confidence": message.confidence,
                "retention_review_at": (
                    message.retention_review_at.isoformat()
                    if message.retention_review_at is not None
                    else None
                ),
                "content_sha256_before": previous_content_hash,
                "content_sha256_after": _content_sha256(message.content),
            },
        )

    async def delete_message(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        message_id: str,
    ) -> Message:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            message_id=message_id,
            action="memory.delete",
        )
        message = await self._load_message(session, conversation_id, message_id)
        message.deleted_at = utc_now()
        return await self._commit_message_mutation(
            session,
            principal,
            message,
            action="memory.message.delete",
            reason="Authorized memory message deletion.",
            metadata={
                "message_id": message.id,
                "conversation_id": message.conversation_id,
                "actor_person_id": principal.person_id,
            },
        )

    async def archive_message(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        message_id: str,
    ) -> Message:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            message_id=message_id,
            action="memory.archive",
        )
        message = await self._load_message(session, conversation_id, message_id)
        if message.archived_at is None:
            message.archived_at = utc_now()
        return await self._commit_message_mutation(
            session,
            principal,
            message,
            action="memory.message.archive",
            reason="Authorized memory message archive.",
            metadata={
                "message_id": message.id,
                "conversation_id": message.conversation_id,
                "actor_person_id": principal.person_id,
            },
        )

    async def restore_message(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        message_id: str,
    ) -> Message:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            message_id=message_id,
            action="memory.restore",
        )
        message = await self._load_message(session, conversation_id, message_id)
        if message.archived_at is None:
            raise InvalidRequest("Message is not archived.")
        message.archived_at = None
        return await self._commit_message_mutation(
            session,
            principal,
            message,
            action="memory.message.restore",
            reason="Authorized memory message restore.",
            metadata={
                "message_id": message.id,
                "conversation_id": message.conversation_id,
                "actor_person_id": principal.person_id,
            },
        )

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
        *,
        include_archived: bool = False,
        include_proposed: bool = False,
        memory_type: str | None = None,
        min_importance: int | None = None,
        min_confidence: float | None = None,
    ) -> list[Message]:
        await authorize_memory_read(session, principal, conversation_id)
        await self._load_conversation(session, conversation_id)
        return await self._load_messages(
            session,
            conversation_id,
            include_archived=include_archived,
            include_proposed=include_proposed,
            memory_type=memory_type,
            min_importance=min_importance,
            min_confidence=min_confidence,
        )

    async def list_conversations(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        include_archived: bool = False,
    ) -> list[Conversation]:
        scopes = await authorize_memory_collection(
            session,
            principal,
            action="memory.list",
            resource="memory:list",
        )
        try:
            statement = (
                select(Conversation)
                .where(Conversation.deleted_at.is_(None))
                .order_by(Conversation.created_at, Conversation.id)
            )
            if not include_archived:
                statement = statement.where(Conversation.archived_at.is_(None))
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

    async def _commit_conversation_mutation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation: Conversation,
        *,
        action: str,
        reason: str,
        metadata: dict[str, object],
    ) -> Conversation:
        try:
            await session.flush()
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action=action,
                decision="allowed",
                resource=f"conversation:{conversation.id}",
                reason=reason,
                metadata=metadata,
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

    async def rename_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        title: str,
    ) -> Conversation:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            require_conversation_owner=True,
            action="memory.conversation.rename.authorize",
        )
        clean_title = _clean_title(title)
        conversation = await self._load_conversation(session, conversation_id)
        conversation.title = clean_title
        conversation.updated_at = utc_now()
        return await self._commit_conversation_mutation(
            session,
            principal,
            conversation,
            action="memory.conversation.rename",
            reason="Authorized conversation rename.",
            metadata={
                "conversation_id": conversation.id,
                "actor_person_id": principal.person_id,
                "title_sha256": _content_sha256(clean_title),
            },
        )

    async def archive_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
    ) -> Conversation:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            require_conversation_owner=True,
            action="memory.conversation.archive.authorize",
        )
        conversation = await self._load_conversation(session, conversation_id)
        already_archived = conversation.archived_at is not None
        if not already_archived:
            now = utc_now()
            conversation.archived_at = now
            conversation.updated_at = now
        return await self._commit_conversation_mutation(
            session,
            principal,
            conversation,
            action="memory.conversation.archive",
            reason="Authorized conversation archive.",
            metadata={
                "conversation_id": conversation.id,
                "actor_person_id": principal.person_id,
                "already_archived": already_archived,
            },
        )

    async def restore_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
    ) -> Conversation:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            require_conversation_owner=True,
            action="memory.conversation.restore.authorize",
        )
        conversation = await self._load_conversation(session, conversation_id)
        if conversation.archived_at is None:
            raise InvalidRequest("Conversation is not archived.")
        conversation.archived_at = None
        conversation.updated_at = utc_now()
        return await self._commit_conversation_mutation(
            session,
            principal,
            conversation,
            action="memory.conversation.restore",
            reason="Authorized conversation restore.",
            metadata={
                "conversation_id": conversation.id,
                "actor_person_id": principal.person_id,
            },
        )

    async def delete_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
    ) -> None:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            require_conversation_owner=True,
            action="memory.conversation.delete.authorize",
        )
        conversation = await self._load_conversation(session, conversation_id)
        now = utc_now()
        conversation.deleted_at = now
        conversation.updated_at = now
        await self._commit_conversation_mutation(
            session,
            principal,
            conversation,
            action="memory.conversation.delete",
            reason="Authorized conversation soft-delete.",
            metadata={
                "conversation_id": conversation.id,
                "actor_person_id": principal.person_id,
            },
        )

    async def search_messages(
        self,
        session: AsyncSession,
        principal: Principal,
        query: str,
        *,
        conversation_id: str | None = None,
        include_archived: bool = False,
        include_proposed: bool = False,
        memory_type: str | None = None,
        min_importance: int | None = None,
        min_confidence: float | None = None,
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
        metadata_filters = _memory_metadata_filters(
            include_proposed=include_proposed,
            memory_type=memory_type,
            min_importance=min_importance,
            min_confidence=min_confidence,
        )
        try:
            statement = (
                select(Message)
                .where(
                    Message.content.contains(query_text, autoescape=True),
                    Message.deleted_at.is_(None),
                    *metadata_filters,
                )
                .order_by(Message.created_at, Message.id)
            )
            if not include_archived:
                statement = statement.where(Message.archived_at.is_(None))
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
        *,
        include_archived: bool = False,
    ) -> dict[str, object]:
        await authorize_memory_read(
            session, principal, conversation_id, action="memory.export"
        )
        conversation = await self._load_conversation(session, conversation_id)
        messages = await self._load_messages(
            session, conversation_id, include_archived=include_archived
        )
        return {"conversation": conversation, "messages": messages}

    async def _load_configured_owner(self, session: AsyncSession) -> Person:
        try:
            result = await session.execute(
                select(Person).where(
                    Person.trust_rank == int(TrustRank.OWNER),
                    Person.is_active.is_(True),
                    Person.revoked_at.is_(None),
                )
            )
            owner = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if owner is None:
            raise PolicyUnavailable("No active owner is configured for sharing.")
        return owner

    async def share_conversation(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        *,
        access_level: str,
        reason: str,
        recipient_person_id: str | None = None,
        expires_in_seconds: int | None = None,
    ) -> ConversationShare:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            require_conversation_owner=True,
            action="memory.share.authorize",
        )
        if access_level not in VALID_SHARE_ACCESS:
            raise InvalidRequest("Share access must be read or write.")
        clean_reason = reason.strip() if isinstance(reason, str) else ""
        if not clean_reason or len(clean_reason) > 500:
            raise InvalidRequest("A share reason is required.")
        if expires_in_seconds is not None and not 60 <= expires_in_seconds <= 31_536_000:
            raise InvalidRequest(
                "Share expiry must be between 60 and 31536000 seconds."
            )
        await self._load_conversation(session, conversation_id)
        if recipient_person_id is None:
            recipient = await self._load_configured_owner(session)
            if recipient.id == principal.person_id:
                raise InvalidRequest("Owner already owns this conversation.")
        else:
            clean_recipient = (
                recipient_person_id.strip()
                if isinstance(recipient_person_id, str)
                else ""
            )
            if not clean_recipient or len(clean_recipient) > 36:
                raise InvalidRequest("Recipient person ID is invalid.")
            try:
                recipient_result = await session.execute(
                    select(Person).where(Person.id == clean_recipient)
                )
                recipient = recipient_result.scalar_one_or_none()
            except SQLAlchemyError as exc:
                await session.rollback()
                raise MemoryUnavailable("Memory storage is unavailable.") from exc
            if recipient is None:
                raise ResourceNotFound("Recipient person not found.")
            if not recipient.is_active or recipient.revoked_at is not None:
                raise InvalidRequest("Recipient person is not active.")
            if recipient.trust_rank == int(TrustRank.PUBLIC):
                raise InvalidRequest("Public users cannot receive private conversation shares.")
            if recipient.id == principal.person_id:
                raise InvalidRequest("A person cannot share a conversation with themselves.")
        expires_at = (
            utc_now() + timedelta(seconds=expires_in_seconds)
            if expires_in_seconds is not None
            else None
        )
        try:
            existing_result = await session.execute(
                select(ConversationShare).where(
                    ConversationShare.conversation_id == conversation_id,
                    ConversationShare.shared_with_person_id == recipient.id,
                    ConversationShare.revoked_at.is_(None),
                )
            )
            existing = existing_result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if existing is not None:
            raise InvalidRequest("Conversation is already shared with the owner.")
        share = ConversationShare(
            id=new_id(),
            conversation_id=conversation_id,
            shared_with_person_id=recipient.id,
            scope="conversation",
            access_level=access_level,
            created_by_person_id=principal.person_id,
            reason=clean_reason,
            created_at=utc_now(),
            expires_at=expires_at,
        )
        try:
            session.add(share)
            await session.flush()
            event = await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="conversation.share",
                decision="allowed",
                resource=f"conversation_share:{share.id}",
                reason=clean_reason,
                metadata={
                    "share_id": share.id,
                    "conversation_id": share.conversation_id,
                    "shared_with_person_id": share.shared_with_person_id,
                    "access_level": share.access_level,
                    "scope": share.scope,
                    "expires_at": (
                        share.expires_at.isoformat()
                        if share.expires_at is not None
                        else None
                    ),
                    "created_by_person_id": share.created_by_person_id,
                },
            )
            share.created_audit_event_id = event.id
            await session.commit()
            await session.refresh(share)
        except IntegrityError as exc:
            await session.rollback()
            raise InvalidRequest("Conversation is already shared with the owner.") from exc
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        return share

    async def revoke_conversation_share(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        share_id: str,
        *,
        reason: str,
    ) -> ConversationShare:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            require_conversation_owner=True,
            action="memory.share.revoke.authorize",
        )
        clean_reason = reason.strip() if isinstance(reason, str) else ""
        if not clean_reason or len(clean_reason) > 500:
            raise InvalidRequest("A revocation reason is required.")
        try:
            result = await session.execute(
                select(ConversationShare).where(
                    ConversationShare.id == share_id,
                    ConversationShare.conversation_id == conversation_id,
                    ConversationShare.revoked_at.is_(None),
                )
            )
            share = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if share is None:
            raise ResourceNotFound("Conversation share not found.")
        share.revoked_at = utc_now()
        share.revoked_by_person_id = principal.person_id
        share.revocation_reason = clean_reason
        try:
            await session.flush()
            event = await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="conversation.share.revoke",
                decision="allowed",
                resource=f"conversation_share:{share.id}",
                reason=clean_reason,
                metadata={
                    "share_id": share.id,
                    "conversation_id": share.conversation_id,
                    "shared_with_person_id": share.shared_with_person_id,
                    "access_level": share.access_level,
                    "revoked_by_person_id": principal.person_id,
                },
            )
            share.revoked_audit_event_id = event.id
            await session.commit()
            await session.refresh(share)
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        return share
