"""Bounded, auditable memory pruning for active memory records.

Pruning is opt-in and bounded by an explicit conversation scope, a record
limit, an age and importance threshold, a time limit, and an allowed
operation. Suggest and archive are non-destructive. Destructive deletion is
owner-only. Every run writes one content-free audit event in the same
transaction as any mutation.
"""

from __future__ import annotations

import re
from datetime import timedelta
from time import monotonic
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.approvals import _reject_secret_string
from src.api.audit import AuditUnavailable, add_audit_event
from src.api.errors import InvalidRequest
from src.api.models import Conversation, MemoryRecord, utc_now
from src.api.policy import (
    PolicyDenied,
    PolicyUnavailable,
    authorize_memory_read,
    authorize_memory_write,
)
from src.api.security import Principal, TrustRank
from src.memory.service import MemoryUnavailable

VALID_PRUNE_OPERATIONS = frozenset({"suggest", "archive", "delete"})
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


def _clean_identifier(value: Any, label: str, *, max_length: int = 36) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > max_length
        or not IDENTIFIER_PATTERN.fullmatch(value)
    ):
        raise InvalidRequest(f"The {label} is invalid.")
    return value


def _validate_bounds(
    *,
    older_than_days: int,
    max_importance: int,
    max_records: int,
    time_limit_ms: int,
    operation: str,
    reason: str,
) -> str:
    if operation not in VALID_PRUNE_OPERATIONS:
        raise InvalidRequest("Unknown pruning operation.")
    if not 1 <= older_than_days <= 3650:
        raise InvalidRequest("Pruning age must be between 1 and 3650 days.")
    if isinstance(max_importance, bool) or not 0 <= max_importance <= 3:
        raise InvalidRequest("Pruning importance must be between 0 and 3.")
    if not 1 <= max_records <= 200:
        raise InvalidRequest("Pruning record limit must be between 1 and 200.")
    if not 50 <= time_limit_ms <= 10_000:
        raise InvalidRequest("Pruning time limit must be between 50 and 10000 ms.")
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
        raise InvalidRequest("A pruning reason is required.")
    clean_reason = reason.strip()
    _reject_secret_string(clean_reason)
    return clean_reason


class MemoryPruningService:
    """Bounded memory pruning service with explicit scope and audit."""

    async def _candidates(
        self,
        session: AsyncSession,
        *,
        conversation_id: str,
        owner_person_id: str | None,
        older_than_days: int,
        max_importance: int,
        max_records: int,
        operation: str,
        effective_rank: TrustRank,
        principal: Principal,
    ) -> list[MemoryRecord]:
        cutoff = utc_now() - timedelta(days=older_than_days)
        conditions: list[Any] = [
            MemoryRecord.conversation_id == conversation_id,
            Conversation.deleted_at.is_(None),
            MemoryRecord.deleted_at.is_(None),
            MemoryRecord.state == "active",
            MemoryRecord.archived_at.is_(None),
            MemoryRecord.review_state == "committed",
            MemoryRecord.observed_at < cutoff,
            MemoryRecord.importance <= max_importance,
            MemoryRecord.claim_status != "disputed",
        ]
        if effective_rank != TrustRank.OWNER:
            conditions.append(MemoryRecord.owner_person_id == principal.person_id)
        elif owner_person_id is not None:
            conditions.append(MemoryRecord.owner_person_id == owner_person_id)
        if operation == "delete":
            conditions.append(MemoryRecord.correction_reference.is_(None))
            conditions.append(MemoryRecord.corrected_at.is_(None))
        try:
            result = await session.execute(
                select(MemoryRecord)
                .join(Conversation, MemoryRecord.conversation_id == Conversation.id)
                .where(*conditions)
                .order_by(MemoryRecord.observed_at, MemoryRecord.id)
                .limit(max_records)
            )
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise MemoryUnavailable("Memory storage is unavailable.") from exc

    async def run(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        conversation_id: str,
        owner_person_id: str | None = None,
        older_than_days: int = 30,
        max_importance: int = 1,
        max_records: int = 100,
        time_limit_ms: int = 2000,
        operation: str = "suggest",
        dry_run: bool = True,
        reason: str = "Memory maintenance",
    ) -> dict[str, Any]:
        clean_conversation = _clean_identifier(conversation_id, "conversation ID")
        clean_owner_scope = (
            _clean_identifier(owner_person_id, "owner person ID")
            if owner_person_id is not None
            else None
        )
        clean_reason = _validate_bounds(
            older_than_days=older_than_days,
            max_importance=max_importance,
            max_records=max_records,
            time_limit_ms=time_limit_ms,
            operation=operation,
            reason=reason,
        )
        if operation == "delete":
            result = await authorize_memory_write(
                session,
                principal,
                conversation_id=clean_conversation,
                record_owner_person_id=clean_owner_scope,
                require_owner=True,
                action="memory.prune.delete",
            )
        elif operation == "archive":
            result = await authorize_memory_write(
                session,
                principal,
                conversation_id=clean_conversation,
                record_owner_person_id=clean_owner_scope,
                action="memory.prune.archive",
            )
        else:
            result = await authorize_memory_read(
                session,
                principal,
                clean_conversation,
                action="memory.prune.suggest",
            )
        if (
            operation == "suggest"
            and result.effective_rank != TrustRank.OWNER
            and clean_owner_scope is not None
            and clean_owner_scope != principal.person_id
        ):
            try:
                await add_audit_event(
                    session,
                    actor_id=principal.person_id,
                    action="memory.prune.suggest",
                    decision="denied",
                    resource=f"conversation:{clean_conversation}:prune",
                    reason="A non-owner cannot prune another person's memory scope.",
                    metadata={
                        "conversation_id": clean_conversation,
                        "actor_person_id": principal.person_id,
                        "requested_owner_person_id": clean_owner_scope,
                    },
                )
                await session.commit()
            except AuditUnavailable as exc:
                await session.rollback()
                raise PolicyUnavailable(str(exc)) from exc
            except SQLAlchemyError as exc:
                await session.rollback()
                raise MemoryUnavailable("Memory storage is unavailable.") from exc
            raise PolicyDenied("A non-owner cannot prune another person's memory scope.")

        candidates = await self._candidates(
            session,
            conversation_id=clean_conversation,
            owner_person_id=clean_owner_scope,
            older_than_days=older_than_days,
            max_importance=max_importance,
            max_records=max_records,
            operation=operation,
            effective_rank=result.effective_rank,
            principal=principal,
        )
        candidate_payload = [
            {
                "id": record.id,
                "conversation_id": record.conversation_id,
                "owner_person_id": record.owner_person_id,
                "memory_type": record.memory_type,
                "importance": record.importance,
                "confidence": record.confidence,
                "claim_status": record.claim_status,
                "observed_at": record.observed_at,
                "created_at": record.created_at,
                "state": record.state,
            }
            for record in candidates
        ]
        processed = 0
        stop_condition = "no_candidates"
        if dry_run:
            stop_condition = "dry_run" if candidates else "no_candidates"
        elif operation == "suggest":
            stop_condition = "suggested" if candidates else "no_candidates"
        elif candidates:
            stop_condition = "completed"
            started = monotonic()
            now = utc_now()
            for record in candidates:
                elapsed_ms = (monotonic() - started) * 1000
                if elapsed_ms > time_limit_ms:
                    stop_condition = "time_limit"
                    break
                if operation == "archive":
                    record.state = "archived"
                    record.archived_at = now
                else:
                    record.state = "deleted"
                    record.deleted_at = now
                record.updated_at = now
                record.updated_by_person_id = principal.person_id
                processed += 1
                if processed >= max_records:
                    stop_condition = "limit_reached"
                    break
        audit_event = None
        try:
            await session.flush()
            audit_event = await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="memory.prune",
                decision="allowed",
                resource=f"conversation:{clean_conversation}:prune",
                reason=clean_reason,
                metadata={
                    "operation": operation,
                    "dry_run": dry_run,
                    "conversation_id": clean_conversation,
                    "scope_owner_person_id": (
                        clean_owner_scope
                        if clean_owner_scope is not None
                        else (
                            principal.person_id
                            if result.effective_rank != TrustRank.OWNER
                            else None
                        )
                    ),
                    "requesting_person_id": principal.person_id,
                    "older_than_days": older_than_days,
                    "max_importance": max_importance,
                    "max_records": max_records,
                    "time_limit_ms": time_limit_ms,
                    "candidate_count": len(candidates),
                    "processed_count": processed,
                    "stop_condition": stop_condition,
                    "candidate_ids": [record.id for record in candidates],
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
            "operation": operation,
            "dry_run": dry_run,
            "conversation_id": clean_conversation,
            "max_records": max_records,
            "time_limit_ms": time_limit_ms,
            "candidate_count": len(candidates),
            "processed_count": processed,
            "stop_condition": stop_condition,
            "audit_event_id": audit_event.id if audit_event is not None else None,
            "candidates": candidate_payload,
        }
