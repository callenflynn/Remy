from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from src.api.models import AuditEvent, Conversation, Message, new_id, utc_now
from src.api.security import Principal, resolve_principal


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def principal_for(
    database: SimpleNamespace, settings: Any, token: str
) -> Principal:
    async with database.Session() as session:
        return await resolve_principal(session, f"Bearer {token}", settings)


async def audit_events(database: SimpleNamespace, **filters: Any) -> list[AuditEvent]:
    async with database.Session() as session:
        statement = select(AuditEvent).order_by(AuditEvent.created_at, AuditEvent.id)
        for key, value in filters.items():
            statement = statement.where(getattr(AuditEvent, key) == value)
        result = await session.execute(statement)
        return list(result.scalars())


async def create_conversation_with_message(
    database: SimpleNamespace,
    owner_person_id: str,
    title: str,
    content: str,
) -> tuple[str, str]:
    conversation_id = new_id()
    message_id = new_id()
    async with database.Session() as session:
        now = utc_now()
        session.add(
            Conversation(
                id=conversation_id,
                owner_person_id=owner_person_id,
                title=title,
                created_at=now,
                updated_at=now,
            )
        )
        await session.flush()
        session.add(
            Message(
                id=message_id,
                conversation_id=conversation_id,
                actor_person_id=owner_person_id,
                role="user",
                content=content,
                provenance="stated",
                source="chat",
                observed_at=now,
                created_at=now,
            )
        )
        await session.commit()
    return conversation_id, message_id


def metadata(event: AuditEvent) -> dict[str, Any]:
    return json.loads(event.metadata_json or "{}")


async def drop_table(database: SimpleNamespace, table: str) -> None:
    """Drop a table to simulate storage outage; PostgreSQL needs CASCADE for FKs."""
    suffix = " CASCADE" if database.engine.dialect.name == "postgresql" else ""
    async with database.engine.begin() as connection:
        await connection.exec_driver_sql(f"DROP TABLE {table}{suffix}")
