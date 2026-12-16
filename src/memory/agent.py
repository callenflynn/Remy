"""Authorized SQL memory records for the logical memory agent.

The memory agent is not a new authority. It uses the authenticated principal
and the same fail-closed policy functions as the chat agent. Every collection
query applies authorization scope at the SQL query boundary, and every
mutation keeps actor, owner, source, provenance, observation time, and
conversation scope while writing a content-free audit event in the same
transaction.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.approvals import _canonical_parameters, _reject_secret_string
from src.api.audit import AuditUnavailable, add_audit_event
from src.api.errors import InvalidRequest
from src.api.models import Conversation, MemoryRecord, Message, new_id, utc_now
from src.api.policy import (
    PolicyUnavailable,
    authorize_memory_collection,
    authorize_memory_read,
    authorize_memory_write,
)
from src.api.security import Principal
from src.memory.service import MemoryNotFound, MemoryUnavailable

VALID_RECORD_TYPES = frozenset({"fact", "preference", "event", "note", "summary"})
VALID_RECORD_PROVENANCE = frozenset({"stated", "inferred", "imported"})
VALID_CLAIM_STATUS = frozenset({"stated", "inferred", "disputed"})
CORRECTION_REFERENCE_PATTERN = re.compile(r"^[A-Za-z0-9_.:/-]+$")
MAX_CONTENT_LENGTH = 20_000
MAX_REASON_LENGTH = 1_000


def content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _clean_content(content: Any) -> str:
    if not isinstance(content, str) or not content.strip() or len(content) > MAX_CONTENT_LENGTH:
        raise InvalidRequest(
            f"Memory content must be between 1 and {MAX_CONTENT_LENGTH} characters."
        )
    _reject_secret_string(content)
    return content


def _clean_optional_reason(reason: Any, *, required: bool = False, max_length: int = 500) -> str | None:
    if reason is None:
        if required:
            raise InvalidRequest("A reason is required.")
        return None
    if not isinstance(reason, str):
        raise InvalidRequest("The reason is invalid.")
    clean = reason.strip()
    if not clean or len(clean) > max_length:
        raise InvalidRequest(f"The reason must be between 1 and {max_length} characters.")
    _reject_secret_string(clean)
    return clean


def _validate_memory_type(memory_type: Any) -> str:
    if not isinstance(memory_type, str) or memory_type not in VALID_RECORD_TYPES:
        raise InvalidRequest("Memory type is invalid.")
    return memory_type


def _validate_importance(importance: Any) -> int:
    if (
        isinstance(importance, bool)
        or not isinstance(importance, int)
        or not 0 <= importance <= 3
    ):
        raise InvalidRequest("Memory importance must be an integer from 0 to 3.")
    return importance


def _validate_confidence(confidence: Any) -> float:
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise InvalidRequest("Memory confidence must be a finite number from 0 to 1.")
    value = float(confidence)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise InvalidRequest("Memory confidence must be a finite number from 0 to 1.")
    return value


def _validate_provenance(provenance: Any) -> str:
    if not isinstance(provenance, str) or provenance not in VALID_RECORD_PROVENANCE:
        raise InvalidRequest("Memory provenance is invalid.")
    return provenance


def _validate_claim_status(claim_status: Any) -> str:
    if not isinstance(claim_status, str) or claim_status not in VALID_CLAIM_STATUS:
        raise InvalidRequest("Memory claim status is invalid.")
    return claim_status


def _validate_timestamp(value: Any, label: str = "Timestamp") -> datetime:
    if not isinstance(value, datetime):
        raise InvalidRequest(f"{label} must be a timestamp.")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clean_source_reference(source_reference: Any) -> str | None:
    if source_reference is None:
        return None
    if not isinstance(source_reference, str):
        raise InvalidRequest("Source reference is invalid.")
    clean = source_reference.strip()
    if (
        not clean
        or len(clean) > 256
        or any(ord(char) < 32 or ord(char) == 127 for char in clean)
    ):
        raise InvalidRequest("Source reference is invalid.")
    _reject_secret_string(clean)
    return clean


def _clean_correction_reference(correction_reference: Any) -> str:
    if not isinstance(correction_reference, str):
        raise InvalidRequest("Correction reference is invalid.")
    clean = correction_reference.strip()
    if not clean or len(clean) > 128 or not CORRECTION_REFERENCE_PATTERN.fullmatch(clean):
        raise InvalidRequest("Correction reference is invalid.")
    return clean


def _structured_value_json(structured_value: Any) -> str | None:
    if structured_value is None:
        return None
    if not isinstance(structured_value, Mapping):
        raise InvalidRequest("Structured memory value must be an object.")
    return _canonical_parameters(dict(structured_value))


def _decode_structured_value(record: MemoryRecord) -> dict[str, Any] | None:
    if not record.structured_value_json:
        return None
    try:
        decoded = json.loads(record.structured_value_json)
    except json.JSONDecodeError:
        return None
    return decoded if isinstance(decoded, dict) else None


def record_to_dict(record: MemoryRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "owner_person_id": record.owner_person_id,
        "conversation_id": record.conversation_id,
        "source_message_id": record.source_message_id,
        "source_reference": record.source_reference,
        "created_by_person_id": record.created_by_person_id,
        "updated_by_person_id": record.updated_by_person_id,
        "content": record.content,
        "structured_value": _decode_structured_value(record),
        "memory_type": record.memory_type,
        "importance": record.importance,
        "confidence": record.confidence,
        "provenance": record.provenance,
        "claim_status": record.claim_status,
        "review_state": record.review_state,
        "state": record.state,
        "observed_at": record.observed_at,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "archived_at": record.archived_at,
        "deleted_at": record.deleted_at,
        "corrected_at": record.corrected_at,
        "correction_reference": record.correction_reference,
        "reviewed_at": record.reviewed_at,
        "dispute_reason": record.dispute_reason,
    }


def _scope_filters(scopes: set[str]) -> list[Any]:
    conversation_ids = sorted(
        {
            scope.removeprefix("conversation:")
            for scope in scopes
            if scope.startswith("conversation:")
        }
    )
    person_ids = sorted(
        {
            scope.removeprefix("person:")
            for scope in scopes
            if scope.startswith("person:")
        }
    )
    filters: list[Any] = []
    if conversation_ids:
        filters.append(MemoryRecord.conversation_id.in_(conversation_ids))
    if person_ids:
        filters.append(MemoryRecord.owner_person_id.in_(person_ids))
    return filters


async def authorized_record_scopes(
    session: AsyncSession,
    principal: Principal,
    *,
    action: str,
    resource: str,
) -> set[str]:
    scopes = await authorize_memory_collection(
        session,
        principal,
        action=action,
        resource=resource,
    )
    return set(scopes or ())


class MemoryAgentService:
    """Authorized SQL memory record service used by the logical memory agent."""

    async def _load_active_conversation(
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

    async def _load_record_scope(
        self, session: AsyncSession, record_id: str
    ) -> tuple[str, str]:
        try:
            result = await session.execute(
                select(MemoryRecord.conversation_id, MemoryRecord.owner_person_id)
                .join(Conversation, MemoryRecord.conversation_id == Conversation.id)
                .where(
                    MemoryRecord.id == record_id,
                    MemoryRecord.deleted_at.is_(None),
                    Conversation.deleted_at.is_(None),
                )
            )
            row = result.one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if row is None:
            raise MemoryNotFound("Memory record not found.")
        return row[0], row[1]

    async def _load_record(
        self, session: AsyncSession, record_id: str
    ) -> MemoryRecord:
        try:
            result = await session.execute(
                select(MemoryRecord)
                .join(Conversation, MemoryRecord.conversation_id == Conversation.id)
                .where(
                    MemoryRecord.id == record_id,
                    MemoryRecord.deleted_at.is_(None),
                    Conversation.deleted_at.is_(None),
                )
            )
            record = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        if record is None:
            raise MemoryNotFound("Memory record not found.")
        return record

    async def _authorize_read_record(
        self, session: AsyncSession, principal: Principal, record_id: str
    ) -> MemoryRecord:
        conversation_id, _owner_person_id = await self._load_record_scope(
            session, record_id
        )
        await authorize_memory_read(
            session, principal, conversation_id, action="memory.record.read.authorize"
        )
        return await self._load_record(session, record_id)

    async def _authorize_write_record(
        self,
        session: AsyncSession,
        principal: Principal,
        record_id: str,
        *,
        action: str,
    ) -> MemoryRecord:
        conversation_id, owner_person_id = await self._load_record_scope(
            session, record_id
        )
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            record_owner_person_id=owner_person_id,
            action=action,
        )
        return await self._load_record(session, record_id)

    async def _commit_audited_mutation(
        self,
        session: AsyncSession,
        principal: Principal,
        record: MemoryRecord,
        *,
        action: str,
        reason: str,
        metadata: dict[str, Any],
    ) -> MemoryRecord:
        try:
            await session.flush()
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action=action,
                decision="allowed",
                resource=f"memory_record:{record.id}",
                reason=reason,
                metadata=metadata,
            )
            await session.commit()
            await session.refresh(record)
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        return record

    async def propose(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        *,
        content: str,
        memory_type: str = "note",
        importance: int = 1,
        confidence: float = 1.0,
        provenance: str = "stated",
        claim_status: str | None = None,
        structured_value: Mapping[str, Any] | None = None,
        source_message_id: str | None = None,
        source_reference: str | None = None,
        observed_at: datetime | None = None,
        reason: str | None = None,
    ) -> MemoryRecord:
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            action="memory.record.propose.authorize",
        )
        await self._load_active_conversation(session, conversation_id)
        validated_content = _clean_content(content)
        validated_type = _validate_memory_type(memory_type)
        validated_importance = _validate_importance(importance)
        validated_confidence = _validate_confidence(confidence)
        validated_provenance = _validate_provenance(provenance)
        if claim_status is None:
            validated_claim = (
                "inferred" if validated_provenance == "inferred" else "stated"
            )
        else:
            validated_claim = _validate_claim_status(claim_status)
        structured_json = _structured_value_json(structured_value)
        clean_source = _clean_source_reference(source_reference)
        _clean_optional_reason(reason)
        if source_message_id is not None:
            try:
                message_result = await session.execute(
                    select(Message.id).where(
                        Message.id == source_message_id,
                        Message.conversation_id == conversation_id,
                        Message.deleted_at.is_(None),
                    )
                )
                found_message = message_result.scalar_one_or_none()
            except SQLAlchemyError as exc:
                await session.rollback()
                raise MemoryUnavailable("Memory storage is unavailable.") from exc
            if found_message is None:
                raise InvalidRequest(
                    "Source message was not found in this conversation."
                )
        now = utc_now()
        observed = _validate_timestamp(observed_at, "Observation time") if observed_at else now
        record = MemoryRecord(
            id=new_id(),
            owner_person_id=principal.person_id,
            conversation_id=conversation_id,
            source_message_id=source_message_id,
            source_reference=clean_source,
            created_by_person_id=principal.person_id,
            updated_by_person_id=principal.person_id,
            content=validated_content,
            structured_value_json=structured_json,
            memory_type=validated_type,
            importance=validated_importance,
            confidence=validated_confidence,
            provenance=validated_provenance,
            claim_status=validated_claim,
            review_state="proposed",
            state="active",
            observed_at=observed,
            created_at=now,
            updated_at=now,
        )
        session.add(record)
        return await self._commit_audited_mutation(
            session,
            principal,
            record,
            action="memory.record.propose",
            reason="Authorized memory record proposal.",
            metadata={
                "record_id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "actor_person_id": principal.person_id,
                "memory_type": record.memory_type,
                "importance": record.importance,
                "confidence": record.confidence,
                "provenance": record.provenance,
                "claim_status": record.claim_status,
                "review_state": record.review_state,
                "source_message_id": record.source_message_id,
                "source_reference": record.source_reference,
                "content_sha256": content_sha256(record.content),
                "structured_value_sha256": (
                    content_sha256(record.structured_value_json)
                    if record.structured_value_json
                    else None
                ),
                "observed_at": record.observed_at.isoformat(),
            },
        )

    async def get_record(
        self, session: AsyncSession, principal: Principal, record_id: str
    ) -> MemoryRecord:
        return await self._authorize_read_record(session, principal, record_id)

    async def commit_proposal(
        self, session: AsyncSession, principal: Principal, record_id: str
    ) -> MemoryRecord:
        record = await self._authorize_write_record(
            session, principal, record_id, action="memory.record.commit.authorize"
        )
        if record.review_state != "proposed":
            raise InvalidRequest("Memory record is already committed.")
        now = utc_now()
        record.review_state = "committed"
        record.reviewed_at = now
        record.updated_at = now
        record.updated_by_person_id = principal.person_id
        return await self._commit_audited_mutation(
            session,
            principal,
            record,
            action="memory.record.commit",
            reason="Authorized memory record commit.",
            metadata={
                "record_id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "actor_person_id": principal.person_id,
                "previous_review_state": "proposed",
                "review_state": "committed",
                "provenance": record.provenance,
                "claim_status": record.claim_status,
                "source_message_id": record.source_message_id,
                "source_reference": record.source_reference,
                "content_sha256": content_sha256(record.content),
            },
        )

    async def list_proposals(
        self, session: AsyncSession, principal: Principal, conversation_id: str
    ) -> list[MemoryRecord]:
        await authorize_memory_read(
            session, principal, conversation_id, action="memory.record.proposals.authorize"
        )
        await self._load_active_conversation(session, conversation_id)
        try:
            result = await session.execute(
                select(MemoryRecord)
                .join(Conversation, MemoryRecord.conversation_id == Conversation.id)
                .where(
                    MemoryRecord.conversation_id == conversation_id,
                    MemoryRecord.deleted_at.is_(None),
                    MemoryRecord.state == "active",
                    MemoryRecord.review_state == "proposed",
                    Conversation.deleted_at.is_(None),
                )
                .order_by(MemoryRecord.created_at, MemoryRecord.id)
            )
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc

    async def _query_records(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        action: str,
        resource: str,
        conversation_id: str | None,
        state_filter: str,
        include_proposed: bool,
        query_text: str | None,
        limit: int,
        include_archived_flag: bool = False,
    ) -> list[MemoryRecord]:
        if not 1 <= limit <= 200:
            raise InvalidRequest("Memory query limit must be between 1 and 200.")
        conditions: list[Any] = [
            MemoryRecord.deleted_at.is_(None),
            Conversation.deleted_at.is_(None),
        ]
        if not include_proposed:
            conditions.append(MemoryRecord.review_state == "committed")
        if query_text is not None:
            conditions.append(
                MemoryRecord.content.contains(query_text, autoescape=True)
            )
        if conversation_id is not None:
            await authorize_memory_read(
                session, principal, conversation_id, action=action
            )
            await self._load_active_conversation(session, conversation_id)
            conditions.append(MemoryRecord.conversation_id == conversation_id)
        else:
            scopes = await authorized_record_scopes(
                session, principal, action=action, resource=resource
            )
            scope_filters = _scope_filters(scopes)
            if not scope_filters:
                return []
            conditions.extend(scope_filters)
        if state_filter == "active":
            conditions.append(MemoryRecord.state == "active")
            conditions.append(MemoryRecord.archived_at.is_(None))
        elif state_filter == "archived":
            conditions.append(MemoryRecord.state == "archived")
            conditions.append(MemoryRecord.archived_at.is_not(None))
        elif state_filter == "active_or_archived":
            conditions.append(MemoryRecord.state.in_(["active", "archived"]))
            if not include_archived_flag:
                conditions.append(MemoryRecord.state == "active")
                conditions.append(MemoryRecord.archived_at.is_(None))
        try:
            result = await session.execute(
                select(MemoryRecord)
                .join(Conversation, MemoryRecord.conversation_id == Conversation.id)
                .where(*conditions)
                .order_by(
                    MemoryRecord.observed_at.desc(),
                    MemoryRecord.created_at.desc(),
                    MemoryRecord.id.desc(),
                )
                .limit(limit)
            )
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc

    async def recent_records(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        conversation_id: str | None = None,
        include_proposed: bool = False,
        limit: int = 50,
    ) -> list[MemoryRecord]:
        return await self._query_records(
            session,
            principal,
            action="memory.record.recent.authorize",
            resource="memory:recent",
            conversation_id=conversation_id,
            state_filter="active",
            include_proposed=include_proposed,
            query_text=None,
            limit=limit,
        )

    async def archived_records(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        conversation_id: str | None = None,
        include_proposed: bool = False,
        limit: int = 50,
    ) -> list[MemoryRecord]:
        return await self._query_records(
            session,
            principal,
            action="memory.record.archived.authorize",
            resource="memory:archived",
            conversation_id=conversation_id,
            state_filter="archived",
            include_proposed=include_proposed,
            query_text=None,
            limit=limit,
        )

    async def search_records(
        self,
        session: AsyncSession,
        principal: Principal,
        query: str,
        *,
        conversation_id: str | None = None,
        include_archived: bool = False,
        include_proposed: bool = False,
        limit: int = 50,
    ) -> list[MemoryRecord]:
        query_text = query.strip() if isinstance(query, str) else ""
        if not query_text:
            return []
        return await self._query_records(
            session,
            principal,
            action="memory.record.search.authorize",
            resource="memory:record:search",
            conversation_id=conversation_id,
            state_filter="active_or_archived",
            include_proposed=include_proposed,
            query_text=query_text,
            limit=limit,
            include_archived_flag=include_archived,
        )

    async def correct_record(
        self,
        session: AsyncSession,
        principal: Principal,
        record_id: str,
        *,
        content: str | None = None,
        structured_value: Mapping[str, Any] | None = None,
        memory_type: str | None = None,
        importance: int | None = None,
        confidence: float | None = None,
        provenance: str | None = None,
        claim_status: str | None = None,
        correction_reference: str | None = None,
        reason: str | None = None,
    ) -> MemoryRecord:
        if (
            content is None
            and structured_value is None
            and memory_type is None
            and importance is None
            and confidence is None
            and provenance is None
            and claim_status is None
            and correction_reference is None
        ):
            raise InvalidRequest("No memory record changes were supplied.")
        new_content = _clean_content(content) if content is not None else None
        new_structured = (
            _structured_value_json(structured_value)
            if structured_value is not None
            else None
        )
        new_type = (
            _validate_memory_type(memory_type) if memory_type is not None else None
        )
        new_importance = (
            _validate_importance(importance) if importance is not None else None
        )
        new_confidence = (
            _validate_confidence(confidence) if confidence is not None else None
        )
        new_provenance = (
            _validate_provenance(provenance) if provenance is not None else None
        )
        new_claim_status = (
            _validate_claim_status(claim_status) if claim_status is not None else None
        )
        new_reference = (
            _clean_correction_reference(correction_reference)
            if correction_reference is not None
            else new_id()
        )
        _clean_optional_reason(reason)
        record = await self._authorize_write_record(
            session, principal, record_id, action="memory.record.correct.authorize"
        )
        changed: list[str] = []
        previous_content_hash = content_sha256(record.content)
        previous_structured_hash = (
            content_sha256(record.structured_value_json)
            if record.structured_value_json
            else None
        )
        previous = {
            "memory_type": record.memory_type,
            "importance": record.importance,
            "confidence": record.confidence,
            "provenance": record.provenance,
            "claim_status": record.claim_status,
        }
        if new_content is not None:
            record.content = new_content
            changed.append("content")
        if new_structured is not None:
            record.structured_value_json = new_structured
            changed.append("structured_value")
        if new_type is not None:
            record.memory_type = new_type
            changed.append("memory_type")
        if new_importance is not None:
            record.importance = new_importance
            changed.append("importance")
        if new_confidence is not None:
            record.confidence = new_confidence
            changed.append("confidence")
        if new_provenance is not None:
            record.provenance = new_provenance
            changed.append("provenance")
        if new_claim_status is not None:
            record.claim_status = new_claim_status
            changed.append("claim_status")
        now = utc_now()
        record.corrected_at = now
        record.correction_reference = new_reference
        record.reviewed_at = now
        record.updated_at = now
        record.updated_by_person_id = principal.person_id
        return await self._commit_audited_mutation(
            session,
            principal,
            record,
            action="memory.record.correct",
            reason="Authorized memory record correction.",
            metadata={
                "record_id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "actor_person_id": principal.person_id,
                "changed": changed,
                "previous": previous,
                "memory_type": record.memory_type,
                "importance": record.importance,
                "confidence": record.confidence,
                "provenance": record.provenance,
                "claim_status": record.claim_status,
                "correction_reference": record.correction_reference,
                "content_sha256_before": previous_content_hash,
                "content_sha256_after": content_sha256(record.content),
                "structured_value_sha256_before": previous_structured_hash,
                "structured_value_sha256_after": (
                    content_sha256(record.structured_value_json)
                    if record.structured_value_json
                    else None
                ),
                "source_message_id": record.source_message_id,
                "source_reference": record.source_reference,
                "observed_at": record.observed_at.isoformat(),
            },
        )

    async def dispute_record(
        self,
        session: AsyncSession,
        principal: Principal,
        record_id: str,
        *,
        reason: str,
    ) -> MemoryRecord:
        clean_reason = _clean_optional_reason(
            reason, required=True, max_length=MAX_REASON_LENGTH
        )
        assert clean_reason is not None
        record = await self._authorize_write_record(
            session, principal, record_id, action="memory.record.dispute.authorize"
        )
        previous_claim_status = record.claim_status
        now = utc_now()
        record.claim_status = "disputed"
        record.dispute_reason = clean_reason
        record.reviewed_at = now
        record.updated_at = now
        record.updated_by_person_id = principal.person_id
        return await self._commit_audited_mutation(
            session,
            principal,
            record,
            action="memory.record.dispute",
            reason="Authorized memory record dispute.",
            metadata={
                "record_id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "actor_person_id": principal.person_id,
                "previous_claim_status": previous_claim_status,
                "claim_status": record.claim_status,
                "reason_sha256": content_sha256(clean_reason),
                "provenance": record.provenance,
                "source_message_id": record.source_message_id,
                "source_reference": record.source_reference,
                "observed_at": record.observed_at.isoformat(),
            },
        )

    async def archive_record(
        self, session: AsyncSession, principal: Principal, record_id: str
    ) -> MemoryRecord:
        record = await self._authorize_write_record(
            session, principal, record_id, action="memory.record.archive.authorize"
        )
        now = utc_now()
        already_archived = record.state == "archived"
        if not already_archived:
            record.state = "archived"
            record.archived_at = now
            record.updated_at = now
            record.updated_by_person_id = principal.person_id
        return await self._commit_audited_mutation(
            session,
            principal,
            record,
            action="memory.record.archive",
            reason="Authorized memory record archive.",
            metadata={
                "record_id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "actor_person_id": principal.person_id,
                "already_archived": already_archived,
                "state": record.state,
                "provenance": record.provenance,
                "claim_status": record.claim_status,
                "source_message_id": record.source_message_id,
                "source_reference": record.source_reference,
                "observed_at": record.observed_at.isoformat(),
            },
        )

    async def restore_record(
        self, session: AsyncSession, principal: Principal, record_id: str
    ) -> MemoryRecord:
        record = await self._authorize_write_record(
            session, principal, record_id, action="memory.record.restore.authorize"
        )
        if record.state != "archived":
            raise InvalidRequest("Memory record is not archived.")
        record.state = "active"
        record.archived_at = None
        record.updated_at = utc_now()
        record.updated_by_person_id = principal.person_id
        return await self._commit_audited_mutation(
            session,
            principal,
            record,
            action="memory.record.restore",
            reason="Authorized memory record restore.",
            metadata={
                "record_id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "actor_person_id": principal.person_id,
                "state": record.state,
                "provenance": record.provenance,
                "claim_status": record.claim_status,
                "source_message_id": record.source_message_id,
                "source_reference": record.source_reference,
                "observed_at": record.observed_at.isoformat(),
            },
        )

    async def soft_delete_record(
        self, session: AsyncSession, principal: Principal, record_id: str
    ) -> MemoryRecord:
        record = await self._authorize_write_record(
            session, principal, record_id, action="memory.record.delete.authorize"
        )
        now = utc_now()
        record.state = "deleted"
        record.deleted_at = now
        record.updated_at = now
        record.updated_by_person_id = principal.person_id
        return await self._commit_audited_mutation(
            session,
            principal,
            record,
            action="memory.record.delete",
            reason="Authorized memory record soft-delete.",
            metadata={
                "record_id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "actor_person_id": principal.person_id,
                "state": record.state,
                "provenance": record.provenance,
                "claim_status": record.claim_status,
                "source_message_id": record.source_message_id,
                "source_reference": record.source_reference,
                "observed_at": record.observed_at.isoformat(),
            },
        )

    async def export_records(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        *,
        include_archived: bool = False,
        include_proposed: bool = False,
    ) -> dict[str, Any]:
        await authorize_memory_read(
            session, principal, conversation_id, action="memory.record.export.authorize"
        )
        conversation = await self._load_active_conversation(session, conversation_id)
        conditions: list[Any] = [
            MemoryRecord.conversation_id == conversation_id,
            MemoryRecord.deleted_at.is_(None),
        ]
        if not include_proposed:
            conditions.append(MemoryRecord.review_state == "committed")
        if include_archived:
            conditions.append(MemoryRecord.state.in_(["active", "archived"]))
        else:
            conditions.append(MemoryRecord.state == "active")
            conditions.append(MemoryRecord.archived_at.is_(None))
        try:
            result = await session.execute(
                select(MemoryRecord)
                .where(*conditions)
                .order_by(MemoryRecord.created_at, MemoryRecord.id)
            )
            records = list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        try:
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="memory.record.export",
                decision="allowed",
                resource=f"memory_records:{conversation_id}",
                reason="Authorized memory record export.",
                metadata={
                    "conversation_id": conversation_id,
                    "actor_person_id": principal.person_id,
                    "record_count": len(records),
                    "include_archived": include_archived,
                    "include_proposed": include_proposed,
                },
            )
            await session.commit()
        except AuditUnavailable as exc:
            await session.rollback()
            raise PolicyUnavailable(str(exc)) from exc
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc
        return {
            "conversation_id": conversation.id,
            "record_count": len(records),
            "records": [record_to_dict(record) for record in records],
        }
