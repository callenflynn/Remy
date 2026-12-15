"""Append-only audit records for identity, authorization, and rank changes."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.api.models import AuditEvent


class AuditUnavailable(RuntimeError):
    """Raised when a required audit record cannot be persisted."""


async def record_audit(
    session: AsyncSession,
    *,
    actor_id: str,
    action: str,
    decision: str,
    resource: str,
    reason: str,
    metadata: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """Write one immutable decision record and fail if the database cannot commit it."""
    event = AuditEvent(
        actor_id=actor_id,
        action=action,
        decision=decision,
        resource=resource,
        reason=reason,
        metadata_json=json.dumps(dict(metadata or {}), sort_keys=True),
    )
    try:
        session.add(event)
        await session.commit()
        await session.refresh(event)
    except Exception as exc:  # pragma: no cover - database-specific failures
        await session.rollback()
        raise AuditUnavailable("The audit service is unavailable; the action was not authorized.") from exc
    return event
