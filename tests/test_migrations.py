from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from src.api import migrations as migrations_module
from src.api.audit import record_audit
from src.api.migrations import _install_audit_guards, apply_migrations
from src.api.models import (
    Approval,
    Artifact,
    AuditEvent,
    Conversation,
    ConversationShare,
    ImmutableAuditError,
    MemoryRecord,
    Person,
    new_id,
    utc_now,
)
from tests.support import audit_events


async def _table_names(connection) -> set[str]:
    if connection.dialect.name == "sqlite":
        rows = await connection.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        )
        return {row[0] for row in rows}
    rows = await connection.execute(
        text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema()"
        )
    )
    return {row[0] for row in rows}


async def _table_columns(connection, table: str) -> set[str]:
    if connection.dialect.name == "sqlite":
        rows = await connection.execute(text(f"PRAGMA table_info({table})"))
        return {row[1] for row in rows}
    rows = await connection.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :table"
        ),
        {"table": table},
    )
    return {row[0] for row in rows}


async def _index_pairs(connection) -> set[tuple[str, str]]:
    if connection.dialect.name == "sqlite":
        rows = await connection.execute(
            text("SELECT name, tbl_name FROM sqlite_master WHERE type = 'index'")
        )
        return {(row[0], row[1]) for row in rows}
    rows = await connection.execute(
        text(
            "SELECT indexname, tablename FROM pg_indexes "
            "WHERE schemaname = current_schema()"
        )
    )
    return {(row[0], row[1]) for row in rows}


async def test_migrations_are_versioned_and_idempotent(database) -> None:
    assert await apply_migrations(database.engine) == []
    async with database.engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT version FROM schema_migrations ORDER BY version")
        )
        versions = [row[0] for row in rows]
    assert versions == [
        "0001_initial",
        "0002_audit_append_only",
        "0003_single_owner",
        "0004_approvals",
        "0005_memory_lifecycle",
        "0006_conversation_shares",
        "0007_approval_expiry",
        "0008_memory_records",
        "0009_approval_context",
        "0010_memory_records",
        "0011_share_expiry",
        "0012_artifacts",
        "0013_conversation_lifecycle",
        "0014_auth_credentials",
        "0015_cron_jobs",
    ]
    async with database.engine.connect() as connection:
        names = await _table_names(connection)
    assert {
        "people",
        "person_external_identities",
        "agent_profiles",
        "trust_grants",
        "audit_events",
        "conversations",
        "messages",
        "memory_records",
        "artifacts",
        "person_credentials",
        "person_sessions",
        "cron_jobs",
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


async def test_fresh_migrations_record_audit_guard_in_version_order(
    tmp_path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    try:
        applied = await apply_migrations(engine)
        assert applied == [
            "0001_initial",
            "0002_audit_append_only",
            "0003_single_owner",
            "0004_approvals",
            "0005_memory_lifecycle",
            "0006_conversation_shares",
            "0007_approval_expiry",
            "0008_memory_records",
            "0009_approval_context",
            "0010_memory_records",
            "0011_share_expiry",
            "0012_artifacts",
            "0013_conversation_lifecycle",
            "0014_auth_credentials",
            "0015_cron_jobs",
        ]
    finally:
        await engine.dispose()


async def test_partial_migration_rolls_back_without_recording_version(
    tmp_path, monkeypatch
) -> None:
    migration_dir = tmp_path / "migrations"
    migration_dir.mkdir()
    (migration_dir / "0001_broken.sql").write_text(
        "CREATE TABLE partial_table (id INTEGER);\nNOT VALID SQL;\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(migrations_module, "MIGRATIONS_DIR", migration_dir)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'partial.db'}")
    try:
        with pytest.raises(SQLAlchemyError):
            await apply_migrations(engine)
        async with engine.connect() as connection:
            table_rows = await connection.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            )
            tables = {row[0] for row in table_rows}
            assert "partial_table" not in tables
            if "schema_migrations" in tables:
                version_rows = await connection.execute(
                    text("SELECT version FROM schema_migrations")
                )
                assert [row[0] for row in version_rows] == []
    finally:
        await engine.dispose()


class _FakeConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def exec_driver_sql(self, statement: str) -> None:
        self.statements.append(statement)


async def test_postgresql_audit_guard_sql_is_well_formed() -> None:
    connection = _FakeConnection()
    await _install_audit_guards(connection, "postgresql")
    joined = "\n".join(connection.statements)
    assert "CREATE OR REPLACE FUNCTION remy_audit_events_append_only" in joined
    assert "DROP TRIGGER IF EXISTS audit_events_append_only ON audit_events" in joined
    assert "BEFORE UPDATE OR DELETE ON audit_events" in joined
    assert "EXECUTE FUNCTION remy_audit_events_append_only()" in joined
    with pytest.raises(RuntimeError):
        await _install_audit_guards(connection, "mysql")
    assert "RAISE EXCEPTION 'audit_events is append-only'" in joined
    assert "FOR EACH ROW EXECUTE FUNCTION" in joined


async def test_later_migrations_create_expected_columns_and_indexes(seeded) -> None:
    database = seeded.database
    async with database.engine.connect() as connection:
        approval_columns = await _table_columns(connection, "approvals")
        message_columns = await _table_columns(connection, "messages")
        share_columns = await _table_columns(connection, "conversation_shares")
        indexes = await _index_pairs(connection)
    assert {
        "requested_by_person_id",
        "action",
        "resource",
        "parameters_json",
        "reason",
        "status",
        "created_at",
        "expires_at",
        "decided_at",
        "decided_by_person_id",
        "decision_reason",
        "consumed_at",
        "expired_at",
        "request_id",
        "conversation_id",
        "created_audit_event_id",
        "decided_audit_event_id",
        "consumed_audit_event_id",
    } <= approval_columns
    assert {
        "edited_at",
        "deleted_at",
        "archived_at",
        "memory_type",
        "importance",
        "confidence",
        "review_state",
        "retention_review_at",
    } <= message_columns
    assert {
        "conversation_id",
        "shared_with_person_id",
        "access_level",
        "created_by_person_id",
        "reason",
        "created_at",
        "revoked_at",
        "revoked_by_person_id",
        "revocation_reason",
        "created_audit_event_id",
        "revoked_audit_event_id",
        "scope",
        "expires_at",
    } <= share_columns
    async with database.engine.connect() as connection:
        conversation_columns = await _table_columns(connection, "conversations")
        record_columns = await _table_columns(connection, "memory_records")
        artifact_columns = await _table_columns(connection, "artifacts")
        credential_columns = await _table_columns(connection, "person_credentials")
        session_columns = await _table_columns(connection, "person_sessions")
        cron_columns = await _table_columns(connection, "cron_jobs")
    assert {
        "person_id",
        "username",
        "password_hash",
        "password_changed_at",
        "created_at",
        "updated_at",
    } <= credential_columns
    assert {"id", "person_id", "token_hash", "expires_at", "revoked_at"} <= session_columns
    assert {"id", "owner_person_id", "prompt", "schedule", "next_run_at"} <= cron_columns
    assert {"archived_at", "deleted_at"} <= conversation_columns
    assert {
        "owner_person_id",
        "conversation_id",
        "source_message_id",
        "content",
        "memory_type",
        "importance",
        "confidence",
        "provenance",
        "claim_status",
        "review_state",
        "state",
        "observed_at",
        "created_at",
        "updated_at",
        "archived_at",
        "deleted_at",
        "correction_reference",
        "reviewed_at",
    } <= record_columns
    assert {
        "owner_person_id",
        "conversation_id",
        "source_message_id",
        "artifact_type",
        "title",
        "payload_json",
        "provenance",
        "status",
        "error_code",
        "error_message",
        "provider",
        "model",
        "storage_ref",
        "alt_text",
        "created_at",
        "updated_at",
        "deleted_at",
    } <= artifact_columns
    for expected in (
        ("ix_approvals_requested_by_person_id", "approvals"),
        ("ix_approvals_status", "approvals"),
        ("ix_approvals_action_resource", "approvals"),
        ("ix_approvals_expired_at", "approvals"),
        ("ix_approvals_request_id", "approvals"),
        ("ix_approvals_conversation_id", "approvals"),
        ("ix_messages_deleted_at", "messages"),
        ("ix_messages_archived_at", "messages"),
        ("ix_messages_review_state", "messages"),
        ("ix_messages_retention_review_at", "messages"),
        ("uq_conversation_shares_active", "conversation_shares"),
        ("ix_conversation_shares_shared_with", "conversation_shares"),
        ("ix_conversation_shares_expires_at", "conversation_shares"),
        ("ix_memory_records_conversation_id", "memory_records"),
        ("ix_memory_records_state", "memory_records"),
        ("ix_memory_records_review_state", "memory_records"),
        ("ix_artifacts_conversation_id", "artifacts"),
        ("ix_artifacts_owner_person_id", "artifacts"),
        ("ix_conversations_archived_at", "conversations"),
        ("ix_conversations_deleted_at", "conversations"),
    ):
        assert expected in indexes


async def test_later_migration_constraints_reject_invalid_rows_and_orphans(
    seeded,
) -> None:
    database = seeded.database
    now = utc_now()
    async with database.Session() as session:
        session.add(
            Approval(
                id=new_id(),
                requested_by_person_id=seeded.owner_id,
                action="terminal.execute",
                resource="terminal:vm",
                parameters_json="{}",
                reason="invalid status",
                status="bogus",
                created_at=now,
                expires_at=now + timedelta(minutes=5),
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    async with database.Session() as session:
        session.add(
            Approval(
                id=new_id(),
                requested_by_person_id="missing-person",
                action="terminal.execute",
                resource="terminal:vm",
                parameters_json="{}",
                reason="orphan approval",
                status="pending",
                created_at=now,
                expires_at=now + timedelta(minutes=5),
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    conversation_id = new_id()
    async with database.Session() as session:
        session.add(
            Conversation(
                id=conversation_id,
                owner_person_id=seeded.owner_id,
                title="Migration share",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    async with database.Session() as session:
        session.add(
            ConversationShare(
                id=new_id(),
                conversation_id=conversation_id,
                shared_with_person_id=seeded.owner_id,
                access_level="bogus",
                created_by_person_id=seeded.trusted_id,
                reason="invalid access",
                created_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    async with database.Session() as session:
        session.add(
            ConversationShare(
                id=new_id(),
                conversation_id="missing-conversation",
                shared_with_person_id=seeded.owner_id,
                access_level="read",
                created_by_person_id=seeded.trusted_id,
                reason="orphan share",
                created_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    first_share_id = new_id()
    async with database.Session() as session:
        session.add(
            ConversationShare(
                id=first_share_id,
                conversation_id=conversation_id,
                shared_with_person_id=seeded.owner_id,
                access_level="read",
                created_by_person_id=seeded.trusted_id,
                reason="first active share",
                created_at=now,
            )
        )
        await session.commit()

    async with database.Session() as session:
        session.add(
            ConversationShare(
                id=new_id(),
                conversation_id=conversation_id,
                shared_with_person_id=seeded.owner_id,
                access_level="write",
                created_by_person_id=seeded.trusted_id,
                reason="duplicate active share",
                created_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    async with database.Session() as session:
        first_share = await session.get(ConversationShare, first_share_id)
        assert first_share is not None
        first_share.revoked_at = now
        await session.commit()
        session.add(
            ConversationShare(
                id=new_id(),
                conversation_id=conversation_id,
                shared_with_person_id=seeded.owner_id,
                access_level="write",
                created_by_person_id=seeded.trusted_id,
                reason="new active share after revoke",
                created_at=now,
            )
        )
        await session.commit()

    async with database.Session() as session:
        await session.execute(
            text("DELETE FROM conversations WHERE id = :id"),
            {"id": conversation_id},
        )
        await session.commit()
    async with database.Session() as session:
        shares = (
            await session.execute(
                select(ConversationShare).where(
                    ConversationShare.conversation_id == conversation_id
                )
            )
        ).scalars().all()
    assert shares == []


async def test_migration_sql_shape_is_postgresql_compatible() -> None:
    files = sorted(migrations_module.MIGRATIONS_DIR.glob("*.sql"))
    assert [path.stem for path in files] == [
        "0001_initial",
        "0003_single_owner",
        "0004_approvals",
        "0005_memory_lifecycle",
        "0006_conversation_shares",
        "0007_approval_expiry",
        "0008_memory_records",
        "0009_approval_context",
        "0010_memory_records",
        "0011_share_expiry",
        "0012_artifacts",
        "0013_conversation_lifecycle",
        "0014_auth_credentials",
        "0015_cron_jobs",
    ]
    scripts = {
        path.stem: path.read_text(encoding="utf-8") for path in files
    }
    approvals = scripts["0004_approvals"]
    assert "CHECK (status IN ('pending', 'approved', 'denied'))" in approvals
    assert "REFERENCES people(id)" in approvals
    assert "CREATE INDEX ix_approvals_action_resource" in approvals
    assert "expires_at TIMESTAMP WITH TIME ZONE NOT NULL" in approvals
    lifecycle = scripts["0005_memory_lifecycle"]
    for column in ("edited_at", "deleted_at", "archived_at"):
        assert f"ADD COLUMN {column} TIMESTAMP WITH TIME ZONE" in lifecycle
    shares = scripts["0006_conversation_shares"]
    assert "CHECK (access_level IN ('read', 'write'))" in shares
    assert "CREATE UNIQUE INDEX uq_conversation_shares_active" in shares
    assert "WHERE revoked_at IS NULL" in shares
    assert "ON DELETE CASCADE" in shares
    assert "REFERENCES audit_events(id)" in shares
    expiry = scripts["0007_approval_expiry"]
    assert "ADD COLUMN expired_at TIMESTAMP WITH TIME ZONE" in expiry
    assert "CREATE INDEX ix_approvals_expired_at" in expiry
    memory_metadata = scripts["0008_memory_records"]
    assert "ADD COLUMN memory_type VARCHAR(32)" in memory_metadata
    assert "ADD COLUMN review_state VARCHAR(16)" in memory_metadata
    assert "CHECK (importance BETWEEN 0 AND 3)" in memory_metadata
    assert "ix_messages_retention_review_at" in memory_metadata
    approval_context = scripts["0009_approval_context"]
    assert "ADD COLUMN request_id VARCHAR(64)" in approval_context
    assert "ADD COLUMN consumed_audit_event_id" in approval_context
    memory_table = scripts["0010_memory_records"]
    assert "CREATE TABLE memory_records" in memory_table
    assert "claim_status VARCHAR(16)" in memory_table
    assert "state VARCHAR(16)" in memory_table
    assert "ON DELETE CASCADE" in memory_table
    share_expiry = scripts["0011_share_expiry"]
    assert "ADD COLUMN scope VARCHAR(32)" in share_expiry
    assert "ADD COLUMN expires_at TIMESTAMP WITH TIME ZONE" in share_expiry
    artifacts = scripts["0012_artifacts"]
    assert "CREATE TABLE artifacts" in artifacts
    assert (
        "CHECK (artifact_type IN ('chart', 'table', 'image', 'code', 'file', 'text', 'markdown'))"
        in artifacts
    )
    assert "CHECK (status IN ('pending', 'ready', 'failed'))" in artifacts
    assert "ON DELETE CASCADE" in artifacts
    conversation_lifecycle = scripts["0013_conversation_lifecycle"]
    assert "ADD COLUMN archived_at TIMESTAMP WITH TIME ZONE" in conversation_lifecycle
    assert "ADD COLUMN deleted_at TIMESTAMP WITH TIME ZONE" in conversation_lifecycle
    credentials = scripts["0014_auth_credentials"]
    assert "CREATE TABLE person_credentials" in credentials
    assert "password_hash TEXT NOT NULL" in credentials
    assert "CREATE TABLE person_sessions" in credentials
    assert "token_hash VARCHAR(64) NOT NULL UNIQUE" in credentials
    cron_jobs = scripts["0015_cron_jobs"]
    assert "CREATE TABLE cron_jobs" in cron_jobs
    assert "REFERENCES people(id) ON DELETE CASCADE" in cron_jobs
    assert "ix_cron_jobs_due" in cron_jobs
    for version, script in scripts.items():
        for forbidden in (
            "AUTOINCREMENT",
            "PRAGMA",
            "IFNULL",
            "INSERT OR REPLACE",
        ):
            assert forbidden not in script, (version, forbidden)
        statements = migrations_module._statements(script)
        assert statements
        assert all(statement.strip() for statement in statements)


async def test_audit_guard_version_order_precedes_later_migrations(database) -> None:
    async with database.engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT version FROM schema_migrations ORDER BY version")
        )
        versions = [row[0] for row in rows]
    assert versions.index("0002_audit_append_only") < versions.index(
        "0003_single_owner"
    )
    assert versions.index("0002_audit_append_only") < versions.index(
        "0004_approvals"
    )
    assert versions.index("0004_approvals") < versions.index(
        "0007_approval_expiry"
    )


async def test_memory_and_artifact_constraints_and_cascade(seeded) -> None:
    database = seeded.database
    now = utc_now()
    conversation_id = new_id()
    async with database.Session() as session:
        session.add(
            Conversation(
                id=conversation_id,
                owner_person_id=seeded.owner_id,
                title="Constraint conversation",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    invalid_memory = MemoryRecord(
        id=new_id(),
        owner_person_id=seeded.owner_id,
        conversation_id=conversation_id,
        created_by_person_id=seeded.owner_id,
        updated_by_person_id=seeded.owner_id,
        content="Invalid memory type",
        memory_type="bogus",
        importance=1,
        confidence=0.5,
        provenance="stated",
        claim_status="stated",
        review_state="proposed",
        state="active",
        observed_at=now,
        created_at=now,
        updated_at=now,
    )
    async with database.Session() as session:
        session.add(invalid_memory)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    orphan_memory = MemoryRecord(
        id=new_id(),
        owner_person_id="missing-person",
        conversation_id=conversation_id,
        created_by_person_id=seeded.owner_id,
        updated_by_person_id=seeded.owner_id,
        content="Orphan memory",
        memory_type="note",
        importance=1,
        confidence=0.5,
        provenance="stated",
        claim_status="stated",
        review_state="proposed",
        state="active",
        observed_at=now,
        created_at=now,
        updated_at=now,
    )
    async with database.Session() as session:
        session.add(orphan_memory)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    for bad_type, bad_status in (("binary", "ready"), ("text", "complete")):
        invalid_artifact = Artifact(
            id=new_id(),
            owner_person_id=seeded.owner_id,
            conversation_id=conversation_id,
            artifact_type=bad_type,
            title="Invalid artifact",
            payload_json="{}",
            provenance="chat",
            status=bad_status,
            created_at=now,
            updated_at=now,
        )
        async with database.Session() as session:
            session.add(invalid_artifact)
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

    memory_id = new_id()
    artifact_id = new_id()
    async with database.Session() as session:
        session.add(
            MemoryRecord(
                id=memory_id,
                owner_person_id=seeded.owner_id,
                conversation_id=conversation_id,
                created_by_person_id=seeded.owner_id,
                updated_by_person_id=seeded.owner_id,
                content="Valid memory",
                memory_type="fact",
                importance=2,
                confidence=0.9,
                provenance="stated",
                claim_status="stated",
                review_state="committed",
                state="active",
                observed_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            Artifact(
                id=artifact_id,
                owner_person_id=seeded.owner_id,
                conversation_id=conversation_id,
                artifact_type="chart",
                title="Valid chart",
                payload_json='{"chart_type":"table","columns":["A"],"rows":[[1]]}',
                provenance="chat",
                status="ready",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    async with database.Session() as session:
        await session.execute(
            text("DELETE FROM conversations WHERE id = :id"), {"id": conversation_id}
        )
        await session.commit()
    async with database.Session() as session:
        assert await session.get(MemoryRecord, memory_id) is None
        assert await session.get(Artifact, artifact_id) is None
