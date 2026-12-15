"""Small versioned SQL migration runner for Remy.

Versioned DDL lives in the repository root `migrations/` directory. This module
does not call SQLAlchemy `create_all`; tests and deployments apply the same
versioned SQL files. The append-only audit trigger is installed per dialect
because SQLite and Postgres use different trigger syntax.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.api.models import utc_now

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
TRIGGER_VERSION = "0002_audit_append_only"


def _statements(script: str) -> list[str]:
    lines = [line for line in script.splitlines() if not line.strip().startswith("--")]
    cleaned = "\n".join(lines)
    return [part.strip() for part in cleaned.split(";") if part.strip()]


async def _install_audit_guards(connection: object, dialect: str) -> None:
    if dialect == "sqlite":
        await connection.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS audit_events_no_update "
            "BEFORE UPDATE ON audit_events "
            "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END"
        )
        await connection.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS audit_events_no_delete "
            "BEFORE DELETE ON audit_events "
            "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END"
        )
    elif dialect == "postgresql":
        await connection.exec_driver_sql(
            "CREATE OR REPLACE FUNCTION remy_audit_events_append_only() "
            "RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'audit_events is append-only'; END; "
            "$$ LANGUAGE plpgsql"
        )
        await connection.exec_driver_sql(
            "DROP TRIGGER IF EXISTS audit_events_append_only ON audit_events"
        )
        await connection.exec_driver_sql(
            "CREATE TRIGGER audit_events_append_only "
            "BEFORE UPDATE OR DELETE ON audit_events "
            "FOR EACH ROW EXECUTE FUNCTION remy_audit_events_append_only()"
        )
    else:  # pragma: no cover - other databases are not supported yet
        raise RuntimeError(f"Append-only audit guards are not implemented for {dialect}.")


async def apply_migrations(engine: AsyncEngine) -> list[str]:
    migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not migration_files:
        raise RuntimeError(f"No versioned SQL migrations found in {MIGRATIONS_DIR}.")
    if any(path.stem == TRIGGER_VERSION for path in migration_files):
        raise RuntimeError(
            f"SQL migration conflicts with reserved version {TRIGGER_VERSION}."
        )
    steps: list[tuple[str, Path | None]] = [
        (path.stem, path) for path in migration_files
    ]
    steps.append((TRIGGER_VERSION, None))
    steps.sort(key=lambda step: step[0])
    applied_now: list[str] = []
    async with engine.begin() as connection:
        if connection.dialect.name == "sqlite":
            # SQLite's default driver mode does not open a transaction for DDL.
            # Start it explicitly so a failing migration rolls back all DDL/DML.
            await connection.exec_driver_sql("BEGIN IMMEDIATE")
        await connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version VARCHAR(255) PRIMARY KEY, "
                "applied_at TIMESTAMP WITH TIME ZONE NOT NULL)"
            )
        )
        result = await connection.execute(text("SELECT version FROM schema_migrations"))
        applied = {row[0] for row in result.all()}

        for version, path in steps:
            if version in applied:
                continue
            if path is None:
                await _install_audit_guards(connection, connection.dialect.name)
            else:
                for statement in _statements(path.read_text(encoding="utf-8")):
                    await connection.exec_driver_sql(statement)
            await connection.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:version, :applied_at)"
                ),
                {"version": version, "applied_at": utc_now()},
            )
            applied_now.append(version)
    return applied_now


async def migrate_main() -> None:
    from src.api.db import SessionFactory, engine
    from src.api.security import bootstrap_people

    applied = await apply_migrations(engine)
    async with SessionFactory() as session:
        await bootstrap_people(session)
    print(f"Applied migrations: {applied or 'none'}")


if __name__ == "__main__":
    asyncio.run(migrate_main())
