from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from src.api.audit import record_audit
from src.api.migrations import apply_migrations
from src.api.models import AuditEvent, ImmutableAuditError, Person, new_id, utc_now
from tests.support import audit_events


async def test_migrations_are_versioned_and_idempotent(database) -> None:
    assert await apply_migrations(database.engine) == []
    async with database.engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT version FROM schema_migrations ORDER BY version")
        )
        versions = [row[0] for row in rows]
    assert versions == ["0001_initial", "0002_audit_append_only", "0003_single_owner"]
    async with database.engine.connect() as connection:
        tables = await connection.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        )
        names = {row[0] for row in tables}
    assert {
        "people",
        "person_external_identities",
        "agent_profiles",
        "trust_grants",
        "audit_events",
        "conversations",
        "messages",
    } <= names


async def test_audit_records_are_append_only_in_orm_and_database(database) -> None:
    async with database.Session() as session:
        event = await record_audit(
            session,
            actor_id="actor",
            action="test.action",
            decision="allowed",
            resource="test",
            reason="initial",
        )
        event_id = event.id

    async with database.Session() as session:
        loaded = await session.get(AuditEvent, event_id)
        assert loaded is not None
        loaded.reason = "changed"
        with pytest.raises(ImmutableAuditError):
            await session.flush()
        await session.rollback()

    async with database.Session() as session:
        loaded = await session.get(AuditEvent, event_id)
        assert loaded is not None
        await session.delete(loaded)
        with pytest.raises(ImmutableAuditError):
            await session.flush()
        await session.rollback()

    async with database.Session() as session:
        with pytest.raises(SQLAlchemyError):
            await session.execute(
                text("UPDATE audit_events SET reason = 'changed' WHERE id = :id"),
                {"id": event_id},
            )
        await session.rollback()

    async with database.Session() as session:
        with pytest.raises(SQLAlchemyError):
            await session.execute(
                text("DELETE FROM audit_events WHERE id = :id"), {"id": event_id}
            )
        await session.rollback()

    events = await audit_events(database, action="test.action")
    assert len(events) == 1
    assert events[0].reason == "initial"


async def test_database_rejects_a_second_rank_zero_person(database) -> None:
    now = utc_now()
    first = Person(
        id=new_id(),
        subject_id="owner-a",
        trust_rank=0,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    async with database.Session() as session:
        session.add(first)
        await session.commit()

    second = Person(
        id=new_id(),
        subject_id="owner-b",
        trust_rank=0,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    async with database.Session() as session:
        session.add(second)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()
