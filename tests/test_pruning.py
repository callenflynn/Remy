from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from src.api.audit import AuditUnavailable
from src.api.models import MemoryRecord, Person, utc_now
from src.memory import pruning as pruning_module
from tests.support import audit_events, auth, metadata


async def _conversation(client, token: str = "owner-secret", title: str = "Prune") -> str:
    response = await client.post(
        "/v1/memory/conversations", json={"title": title}, headers=auth(token)
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _grant(client, seeded, capability: str, scope: str) -> str:
    response = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": capability,
            "resource_scope": scope,
            "reason": "pruning test",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _old_record(
    client,
    conversation_id: str,
    content: str,
    *,
    token: str = "owner-secret",
    days_old: int = 90,
    importance: int = 1,
) -> dict:
    proposed = await client.post(
        "/v1/memory/agent/propose",
        json={
            "conversation_id": conversation_id,
            "content": content,
            "importance": importance,
            "observed_at": (utc_now() - timedelta(days=days_old)).isoformat(),
        },
        headers=auth(token),
    )
    assert proposed.status_code == 201, proposed.text
    record_id = proposed.json()["id"]
    committed = await client.post(
        f"/v1/memory/agent/records/{record_id}/commit", headers=auth(token)
    )
    assert committed.status_code == 200, committed.text
    return committed.json()


async def test_prune_dry_run_suggest_and_archive_keep_audit_clean(client, seeded) -> None:
    conversation_id = await _conversation(client)
    record = await _old_record(client, conversation_id, "private pruning marker")
    fresh = await _old_record(client, conversation_id, "fresh marker", days_old=1)
    important = await _old_record(
        client, conversation_id, "important marker", importance=3
    )

    preview = await client.get(
        f"/v1/memory/agent/prune/preview?conversation_id={conversation_id}",
        headers=auth("owner-secret"),
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["dry_run"] is True
    assert body["operation"] == "suggest"
    assert body["candidate_count"] == 1
    assert body["processed_count"] == 0
    assert [item["id"] for item in body["candidates"]] == [record["id"]]
    assert "private pruning marker" not in preview.text
    assert body["audit_event_id"] is not None

    suggest = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "suggest",
            "dry_run": False,
            "reason": "weekly memory check",
        },
        headers=auth("owner-secret"),
    )
    assert suggest.status_code == 200, suggest.text
    assert suggest.json()["processed_count"] == 0
    assert suggest.json()["stop_condition"] == "suggested"

    archived = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "archive",
            "dry_run": False,
            "older_than_days": 30,
            "max_importance": 1,
            "max_records": 10,
            "reason": "archive stale low-importance records",
        },
        headers=auth("owner-secret"),
    )
    assert archived.status_code == 200, archived.text
    result = archived.json()
    assert result["operation"] == "archive"
    assert result["dry_run"] is False
    assert result["processed_count"] == 1
    assert result["stop_condition"] == "completed"
    assert [item["id"] for item in result["candidates"]] == [record["id"]]

    async with seeded.database.Session() as session:
        stored = await session.get(MemoryRecord, record["id"])
        fresh_stored = await session.get(MemoryRecord, fresh["id"])
        important_stored = await session.get(MemoryRecord, important["id"])
    assert stored is not None and stored.state == "archived"
    assert fresh_stored is not None and fresh_stored.state == "active"
    assert important_stored is not None and important_stored.state == "active"

    events = await audit_events(seeded.database, action="memory.prune")
    assert len(events) == 3
    for event in events:
        assert "private pruning marker" not in (event.metadata_json or "")
        assert "private pruning marker" not in event.reason
        assert "fresh marker" not in (event.metadata_json or "")
    archive_event = events[-1]
    archive_data = metadata(archive_event)
    assert archive_data["operation"] == "archive"
    assert archive_data["conversation_id"] == conversation_id
    assert archive_data["requesting_person_id"] == seeded.owner_id
    assert archive_data["processed_count"] == 1
    assert record["id"] in archive_data["candidate_ids"]


async def test_prune_respects_limits_time_scope_and_exclusions(client, seeded) -> None:
    conversation_a = await _conversation(client, title="A")
    conversation_b = await _conversation(client, title="B")
    records_a = [
        await _old_record(client, conversation_a, f"old a {index}")
        for index in range(3)
    ]
    record_b = await _old_record(client, conversation_b, "old b")
    disputed = await _old_record(client, conversation_a, "disputed record")
    await client.post(
        f"/v1/memory/agent/records/{disputed['id']}/dispute",
        json={"reason": "not true"},
        headers=auth("owner-secret"),
    )
    corrected = await _old_record(client, conversation_a, "corrected record")
    await client.patch(
        f"/v1/memory/agent/records/{corrected['id']}/correct",
        json={"content": "corrected record v2"},
        headers=auth("owner-secret"),
    )

    limited = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_a,
            "operation": "archive",
            "dry_run": False,
            "max_records": 2,
            "older_than_days": 30,
            "max_importance": 1,
            "reason": "bounded archive",
        },
        headers=auth("owner-secret"),
    )
    assert limited.status_code == 200, limited.text
    limited_body = limited.json()
    assert limited_body["processed_count"] == 2
    assert limited_body["stop_condition"] == "limit_reached"
    assert len(limited_body["candidates"]) == 2

    async with seeded.database.Session() as session:
        b_stored = await session.get(MemoryRecord, record_b["id"])
        disputed_stored = await session.get(MemoryRecord, disputed["id"])
        corrected_stored = await session.get(MemoryRecord, corrected["id"])
        active_a = await session.scalar(
            select(func.count())
            .select_from(MemoryRecord)
            .where(
                MemoryRecord.conversation_id == conversation_a,
                MemoryRecord.state == "active",
            )
        )
    assert b_stored is not None and b_stored.state == "active"
    assert disputed_stored is not None and disputed_stored.state == "active"
    assert corrected_stored is not None and corrected_stored.state == "active"
    assert active_a == 3

    delete_preview = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_a,
            "operation": "delete",
            "dry_run": True,
            "reason": "destructive preview",
        },
        headers=auth("owner-secret"),
    )
    assert delete_preview.status_code == 200, delete_preview.text
    candidate_ids = {item["id"] for item in delete_preview.json()["candidates"]}
    assert disputed["id"] not in candidate_ids
    assert corrected["id"] not in candidate_ids
    assert records_a[0]["id"] not in candidate_ids

    async with seeded.database.Session() as session:
        owner_id = await session.scalar(
            select(Person.id).where(Person.subject_id == "owner")
        )
    wrong_scope = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_b,
            "owner_person_id": owner_id,
            "operation": "archive",
            "dry_run": True,
            "reason": "scope test",
        },
        headers=auth("owner-secret"),
    )
    assert wrong_scope.status_code == 200
    assert [item["id"] for item in wrong_scope.json()["candidates"]] == [record_b["id"]]

    invalid = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_a,
            "operation": "archive",
            "max_records": 0,
            "reason": "invalid",
        },
        headers=auth("owner-secret"),
    )
    assert invalid.status_code == 422


async def test_prune_time_limit_stops_bounded(client, seeded, monkeypatch) -> None:
    conversation_id = await _conversation(client)
    await _old_record(client, conversation_id, "first old")
    await _old_record(client, conversation_id, "second old")
    ticks = iter([0.0, 0.0, 10.0, 10.0, 10.0])
    monkeypatch.setattr(pruning_module, "monotonic", lambda: next(ticks))
    response = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "archive",
            "dry_run": False,
            "time_limit_ms": 50,
            "max_records": 10,
            "reason": "time limit test",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["processed_count"] == 1
    assert body["stop_condition"] == "time_limit"


async def test_prune_is_owner_only_for_delete_and_respects_ranks(client, seeded) -> None:
    conversation_id = await _conversation(client)
    owner_record = await _old_record(client, conversation_id, "owner old record")
    await _grant(client, seeded, "memory:read", f"conversation:{conversation_id}")
    await _grant(client, seeded, "memory:write", f"conversation:{conversation_id}")
    friend = auth("friend-secret")
    friend_record = await _old_record(
        client, conversation_id, "friend old record", token="friend-secret"
    )

    friend_suggest = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "suggest",
            "dry_run": False,
            "reason": "friend suggestion",
        },
        headers=friend,
    )
    assert friend_suggest.status_code == 200, friend_suggest.text
    assert [item["id"] for item in friend_suggest.json()["candidates"]] == [
        friend_record["id"]
    ]

    friend_archive = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "archive",
            "dry_run": False,
            "reason": "friend archive own record",
        },
        headers=friend,
    )
    assert friend_archive.status_code == 200, friend_archive.text
    assert friend_archive.json()["processed_count"] == 1

    for dry_run in (True, False):
        friend_delete = await client.post(
            "/v1/memory/agent/prune",
            json={
                "conversation_id": conversation_id,
                "operation": "delete",
                "dry_run": dry_run,
                "reason": "friend delete attempt",
            },
            headers=friend,
        )
        assert friend_delete.status_code == 403, friend_delete.text

    friend_other_scope = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "owner_person_id": seeded.owner_id,
            "operation": "suggest",
            "dry_run": True,
            "reason": "other scope",
        },
        headers=friend,
    )
    assert friend_other_scope.status_code == 403

    public_denied = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "suggest",
            "dry_run": True,
            "reason": "public attempt",
        },
        headers=auth("public-secret"),
    )
    assert public_denied.status_code == 403

    owner_delete = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "delete",
            "dry_run": False,
            "reason": "owner delete stale",
        },
        headers=auth("owner-secret"),
    )
    assert owner_delete.status_code == 200, owner_delete.text
    deleted_ids = {item["id"] for item in owner_delete.json()["candidates"]}
    assert owner_record["id"] in deleted_ids
    assert friend_record["id"] not in deleted_ids
    async with seeded.database.Session() as session:
        stored_owner = await session.get(MemoryRecord, owner_record["id"])
        stored_friend = await session.get(MemoryRecord, friend_record["id"])
    assert stored_owner is not None and stored_owner.state == "deleted"
    assert stored_friend is not None and stored_friend.state == "archived"

    await client.post(
        f"/v1/people/{seeded.trusted_id}/revoke",
        json={"reason": "revoked"},
        headers=auth("owner-secret"),
    )
    revoked = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "suggest",
            "dry_run": True,
            "reason": "revoked attempt",
        },
        headers=friend,
    )
    assert revoked.status_code == 403


async def test_prune_audit_and_database_failures_fail_closed(
    client, seeded, monkeypatch
) -> None:
    conversation_id = await _conversation(client)
    record = await _old_record(client, conversation_id, "must survive audit failure")

    async def fail_audit(*args, **kwargs):
        raise AuditUnavailable(
            "The audit service is unavailable; the action was not authorized."
        )

    with monkeypatch.context() as patch:
        patch.setattr(pruning_module, "add_audit_event", fail_audit)
        blocked = await client.post(
            "/v1/memory/agent/prune",
            json={
                "conversation_id": conversation_id,
                "operation": "archive",
                "dry_run": False,
                "reason": "audit failure test",
            },
            headers=auth("owner-secret"),
        )
        assert blocked.status_code == 503
    async with seeded.database.Session() as session:
        stored = await session.get(MemoryRecord, record["id"])
    assert stored is not None
    assert stored.state == "active"
    assert stored.archived_at is None

    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE memory_records")
    outage = await client.post(
        "/v1/memory/agent/prune",
        json={
            "conversation_id": conversation_id,
            "operation": "archive",
            "dry_run": True,
            "reason": "outage test",
        },
        headers=auth("owner-secret"),
    )
    assert outage.status_code == 503
    assert "memory_records" not in outage.text
    assert "SELECT" not in outage.text
