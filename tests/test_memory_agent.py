from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from src.api.audit import AuditUnavailable
from src.api.models import MemoryRecord, utc_now
from src.memory import agent as memory_agent_module
from tests.support import audit_events, auth, metadata


async def _conversation(client, token: str = "owner-secret", title: str = "Memory") -> str:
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
            "reason": "memory agent test",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _propose(
    client,
    conversation_id: str,
    content: str,
    token: str = "owner-secret",
    **overrides,
):
    payload = {"conversation_id": conversation_id, "content": content, **overrides}
    return await client.post(
        "/v1/memory/agent/propose", json=payload, headers=auth(token)
    )


async def _propose_and_commit(
    client,
    conversation_id: str,
    content: str,
    token: str = "owner-secret",
    **overrides,
) -> dict:
    proposed = await _propose(client, conversation_id, content, token, **overrides)
    assert proposed.status_code == 201, proposed.text
    record_id = proposed.json()["id"]
    committed = await client.post(
        f"/v1/memory/agent/records/{record_id}/commit", headers=auth(token)
    )
    assert committed.status_code == 200, committed.text
    return committed.json()


async def test_memory_records_proposal_commit_and_tiers(client, seeded) -> None:
    conversation_id = await _conversation(client)
    observed = utc_now() - timedelta(hours=1)
    proposed = await _propose(
        client,
        conversation_id,
        "prefers dark roast coffee",
        structured_value={"drink": "coffee"},
        memory_type="preference",
        importance=3,
        confidence=0.7,
        provenance="inferred",
        source_reference="chat:turn:4",
        observed_at=observed.isoformat(),
    )
    assert proposed.status_code == 201, proposed.text
    record = proposed.json()
    record_id = record["id"]
    assert record["owner_person_id"] == seeded.owner_id
    assert record["created_by_person_id"] == seeded.owner_id
    assert record["conversation_id"] == conversation_id
    assert record["review_state"] == "proposed"
    assert record["state"] == "active"
    assert record["claim_status"] == "inferred"
    assert record["structured_value"] == {"drink": "coffee"}
    assert record["source_reference"] == "chat:turn:4"
    assert record["importance"] == 3
    assert record["confidence"] == 0.7

    recent_default = await client.get(
        "/v1/memory/agent/recent", headers=auth("owner-secret")
    )
    assert recent_default.status_code == 200
    assert recent_default.json() == []
    recent_proposed = await client.get(
        "/v1/memory/agent/recent?include_proposed=true",
        headers=auth("owner-secret"),
    )
    assert [item["id"] for item in recent_proposed.json()] == [record_id]
    proposals = await client.get(
        f"/v1/memory/agent/proposals?conversation_id={conversation_id}",
        headers=auth("owner-secret"),
    )
    assert proposals.status_code == 200
    assert [item["id"] for item in proposals.json()] == [record_id]

    committed = await client.post(
        f"/v1/memory/agent/records/{record_id}/commit",
        headers=auth("owner-secret"),
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["review_state"] == "committed"
    assert committed.json()["reviewed_at"] is not None
    again = await client.post(
        f"/v1/memory/agent/records/{record_id}/commit",
        headers=auth("owner-secret"),
    )
    assert again.status_code == 400

    recent = await client.get("/v1/memory/agent/recent", headers=auth("owner-secret"))
    assert [item["id"] for item in recent.json()] == [record_id]
    assert (await client.get("/v1/memory/agent/archived", headers=auth("owner-secret"))).json() == []

    archived = await client.post(
        f"/v1/memory/agent/records/{record_id}/archive",
        headers=auth("owner-secret"),
    )
    assert archived.status_code == 200
    assert archived.json()["state"] == "archived"
    assert archived.json()["archived_at"] is not None
    assert (
        await client.get("/v1/memory/agent/recent", headers=auth("owner-secret"))
    ).json() == []
    archived_list = await client.get(
        "/v1/memory/agent/archived", headers=auth("owner-secret")
    )
    assert [item["id"] for item in archived_list.json()] == [record_id]
    default_search = await client.get(
        "/v1/memory/agent/search?q=coffee", headers=auth("owner-secret")
    )
    assert default_search.status_code == 200
    assert default_search.json() == []
    archived_search = await client.get(
        "/v1/memory/agent/search?q=coffee&include_archived=true",
        headers=auth("owner-secret"),
    )
    assert [item["id"] for item in archived_search.json()] == [record_id]

    restored = await client.post(
        f"/v1/memory/agent/records/{record_id}/restore",
        headers=auth("owner-secret"),
    )
    assert restored.status_code == 200
    assert restored.json()["state"] == "active"
    assert restored.json()["archived_at"] is None
    assert (
        await client.post(
            f"/v1/memory/agent/records/{record_id}/restore",
            headers=auth("owner-secret"),
        )
    ).status_code == 400
    assert (
        await client.get("/v1/memory/agent/archived", headers=auth("owner-secret"))
    ).json() == []


async def test_memory_correction_dispute_delete_and_export(client, seeded) -> None:
    conversation_id = await _conversation(client)
    committed = await _propose_and_commit(
        client,
        conversation_id,
        "private content marker",
        source_reference="note:1",
        observed_at=(utc_now() - timedelta(days=5)).isoformat(),
    )
    record_id = committed["id"]
    observed_at = committed["observed_at"]

    corrected = await client.patch(
        f"/v1/memory/agent/records/{record_id}/correct",
        json={
            "content": "corrected marker",
            "importance": 3,
            "provenance": "inferred",
            "claim_status": "stated",
            "correction_reference": "ref-1",
            "reason": "user correction",
        },
        headers=auth("owner-secret"),
    )
    assert corrected.status_code == 200, corrected.text
    body = corrected.json()
    assert body["content"] == "corrected marker"
    assert body["importance"] == 3
    assert body["provenance"] == "inferred"
    assert body["claim_status"] == "stated"
    assert body["correction_reference"] == "ref-1"
    assert body["corrected_at"] is not None
    assert body["owner_person_id"] == seeded.owner_id
    assert body["created_by_person_id"] == seeded.owner_id
    assert body["updated_by_person_id"] == seeded.owner_id
    assert body["conversation_id"] == conversation_id
    assert body["source_reference"] == "note:1"
    assert body["observed_at"] == observed_at

    correct_events = await audit_events(seeded.database, action="memory.record.correct")
    assert len(correct_events) == 1
    correct_data = metadata(correct_events[0])
    assert "private content marker" not in (correct_events[0].metadata_json or "")
    assert "corrected marker" not in (correct_events[0].metadata_json or "")
    assert "user correction" not in (correct_events[0].metadata_json or "")
    assert correct_data["content_sha256_before"] != correct_data["content_sha256_after"]

    empty_update = await client.patch(
        f"/v1/memory/agent/records/{record_id}/correct",
        json={"reason": "no changes"},
        headers=auth("owner-secret"),
    )
    assert empty_update.status_code == 400

    disputed = await client.post(
        f"/v1/memory/agent/records/{record_id}/dispute",
        json={"reason": "This claim is wrong."},
        headers=auth("owner-secret"),
    )
    assert disputed.status_code == 200, disputed.text
    assert disputed.json()["claim_status"] == "disputed"
    assert disputed.json()["dispute_reason"] == "This claim is wrong."
    dispute_events = await audit_events(seeded.database, action="memory.record.dispute")
    assert len(dispute_events) == 1
    assert "This claim is wrong." not in (dispute_events[0].metadata_json or "")
    assert metadata(dispute_events[0])["reason_sha256"]

    archived = await client.post(
        f"/v1/memory/agent/records/{record_id}/archive",
        headers=auth("owner-secret"),
    )
    assert archived.status_code == 200
    active_second = await _propose_and_commit(
        client, conversation_id, "second active marker"
    )
    archived_third = await _propose_and_commit(
        client, conversation_id, "third archived marker"
    )
    assert (
        await client.post(
            f"/v1/memory/agent/records/{archived_third['id']}/archive",
            headers=auth("owner-secret"),
        )
    ).status_code == 200

    export_default = await client.get(
        f"/v1/memory/agent/export?conversation_id={conversation_id}",
        headers=auth("owner-secret"),
    )
    assert export_default.status_code == 200
    exported_ids = [item["id"] for item in export_default.json()["records"]]
    assert exported_ids == [active_second["id"]]
    export_archived = await client.get(
        f"/v1/memory/agent/export?conversation_id={conversation_id}&include_archived=true",
        headers=auth("owner-secret"),
    )
    full_ids = {item["id"] for item in export_archived.json()["records"]}
    assert full_ids == {record_id, active_second["id"], archived_third["id"]}
    export_events = await audit_events(seeded.database, action="memory.record.export")
    assert len(export_events) == 2
    assert "private content marker" not in (export_events[0].metadata_json or "")
    assert "corrected marker" not in (export_events[0].metadata_json or "")

    deleted = await client.delete(
        f"/v1/memory/agent/records/{record_id}", headers=auth("owner-secret")
    )
    assert deleted.status_code == 204
    assert (
        await client.get(
            f"/v1/memory/agent/records/{record_id}", headers=auth("owner-secret")
        )
    ).status_code == 404
    assert (
        await client.get(
            f"/v1/memory/agent/records/{record_id}/restore",
            headers=auth("owner-secret"),
        )
    ).status_code == 405
    assert (
        await client.post(
            f"/v1/memory/agent/records/{record_id}/restore",
            headers=auth("owner-secret"),
        )
    ).status_code == 404
    final_export = await client.get(
        f"/v1/memory/agent/export?conversation_id={conversation_id}&include_archived=true",
        headers=auth("owner-secret"),
    )
    assert record_id not in {item["id"] for item in final_export.json()["records"]}
    search_deleted = await client.get(
        "/v1/memory/agent/search?q=corrected&include_archived=true",
        headers=auth("owner-secret"),
    )
    assert search_deleted.json() == []
    async with seeded.database.Session() as session:
        stored = await session.get(MemoryRecord, record_id)
    assert stored is not None
    assert stored.state == "deleted"
    assert stored.deleted_at is not None


async def test_memory_agent_authorization_by_rank_and_scope(client, seeded) -> None:
    conversation_a = await _conversation(client, title="Owner A")
    conversation_b = await _conversation(client, title="Owner B")
    record_a = await _propose_and_commit(client, conversation_a, "alpha marker")
    record_b = await _propose_and_commit(client, conversation_b, "beta marker")

    for token in ("friend-secret", "public-secret"):
        for response in (
            await client.get("/v1/memory/agent/recent", headers=auth(token)),
            await client.get(
                "/v1/memory/agent/archived", headers=auth(token)
            ),
            await client.get(
                "/v1/memory/agent/search?q=marker", headers=auth(token)
            ),
            await client.get(
                f"/v1/memory/agent/export?conversation_id={conversation_a}",
                headers=auth(token),
            ),
            await client.get(
                f"/v1/memory/agent/records/{record_a['id']}", headers=auth(token)
            ),
            await _propose(client, conversation_a, "intrusion", token),
        ):
            assert response.status_code == 403, response.text

    await _grant(client, seeded, "memory:read", f"conversation:{conversation_a}")
    friend = auth("friend-secret")
    recent = await client.get("/v1/memory/agent/recent", headers=friend)
    assert recent.status_code == 200
    assert [item["id"] for item in recent.json()] == [record_a["id"]]
    search = await client.get("/v1/memory/agent/search?q=marker", headers=friend)
    assert [item["id"] for item in search.json()] == [record_a["id"]]
    assert (
        await client.get(
            f"/v1/memory/agent/records/{record_b['id']}", headers=friend
        )
    ).status_code == 403
    assert (
        await client.get(
            f"/v1/memory/agent/recent?conversation_id={conversation_b}",
            headers=friend,
        )
    ).status_code == 403
    assert (
        await client.get(
            f"/v1/memory/agent/export?conversation_id={conversation_b}",
            headers=friend,
        )
    ).status_code == 403
    assert (await _propose(client, conversation_a, "needs write", "friend-secret")).status_code == 403

    await _grant(client, seeded, "memory:write", f"conversation:{conversation_a}")
    friend_record = await _propose_and_commit(
        client, conversation_a, "friend marker", "friend-secret"
    )
    assert friend_record["owner_person_id"] == seeded.trusted_id
    assert friend_record["created_by_person_id"] == seeded.trusted_id
    own_correct = await client.patch(
        f"/v1/memory/agent/records/{friend_record['id']}/correct",
        json={"content": "friend corrected"},
        headers=friend,
    )
    assert own_correct.status_code == 200, own_correct.text
    denied_owner_record = await client.patch(
        f"/v1/memory/agent/records/{record_a['id']}/correct",
        json={"content": "tamper"},
        headers=friend,
    )
    assert denied_owner_record.status_code == 403
    assert "tamper" not in denied_owner_record.text
    assert (
        await client.post(
            f"/v1/memory/agent/records/{record_a['id']}/archive", headers=friend
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"/v1/memory/agent/records/{record_a['id']}", headers=friend
        )
    ).status_code == 403

    await _grant(client, seeded, "memory:write", f"person:{seeded.trusted_id}")
    friend_conversation = await _conversation(client, "friend-secret", "Friend own")
    await _grant(client, seeded, "memory:write", f"conversation:{friend_conversation}")
    await _grant(client, seeded, "memory:read", f"conversation:{friend_conversation}")
    friend_private = await _propose_and_commit(
        client, friend_conversation, "friend private marker", "friend-secret"
    )
    owner_view = await client.get(
        f"/v1/memory/agent/records/{friend_private['id']}",
        headers=auth("owner-secret"),
    )
    assert owner_view.status_code == 403
    owner_recent = await client.get(
        "/v1/memory/agent/recent", headers=auth("owner-secret")
    )
    assert friend_private["id"] not in {item["id"] for item in owner_recent.json()}

    shared = await client.post(
        f"/v1/memory/conversations/{friend_conversation}/shares",
        json={"access_level": "read", "reason": "share memory"},
        headers=friend,
    )
    assert shared.status_code == 201, shared.text
    owner_view_after_share = await client.get(
        f"/v1/memory/agent/records/{friend_private['id']}",
        headers=auth("owner-secret"),
    )
    assert owner_view_after_share.status_code == 200
    revoke = await client.post(
        f"/v1/memory/conversations/{friend_conversation}/shares/{shared.json()['id']}/revoke",
        json={"reason": "done"},
        headers=friend,
    )
    assert revoke.status_code == 200
    owner_view_after_revoke = await client.get(
        f"/v1/memory/agent/records/{friend_private['id']}",
        headers=auth("owner-secret"),
    )
    assert owner_view_after_revoke.status_code == 403
    assert record_b["id"]


async def test_memory_agent_audit_and_database_failures_fail_closed(
    client, seeded, monkeypatch
) -> None:
    conversation_id = await _conversation(client)
    existing = await _propose_and_commit(client, conversation_id, "existing marker")

    async def fail_audit(*args, **kwargs):
        raise AuditUnavailable(
            "The audit service is unavailable; the action was not authorized."
        )

    with monkeypatch.context() as patch:
        patch.setattr(memory_agent_module, "add_audit_event", fail_audit)
        blocked_propose = await _propose(client, conversation_id, "must not persist")
        assert blocked_propose.status_code == 503
        blocked_correct = await client.patch(
            f"/v1/memory/agent/records/{existing['id']}/correct",
            json={"content": "must not change"},
            headers=auth("owner-secret"),
        )
        assert blocked_correct.status_code == 503
        blocked_archive = await client.post(
            f"/v1/memory/agent/records/{existing['id']}/archive",
            headers=auth("owner-secret"),
        )
        assert blocked_archive.status_code == 503
    async with seeded.database.Session() as session:
        count = await session.scalar(select(func.count()).select_from(MemoryRecord))
        stored = await session.get(MemoryRecord, existing["id"])
    assert count == 1
    assert stored is not None
    assert stored.content == "existing marker"
    assert stored.state == "active"

    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE memory_records")
    outage_recent = await client.get(
        "/v1/memory/agent/recent", headers=auth("owner-secret")
    )
    outage_propose = await _propose(client, conversation_id, "outage marker")
    assert outage_recent.status_code == 503
    assert outage_propose.status_code == 503
    assert "memory_records" not in outage_recent.text
    assert "SELECT" not in outage_recent.text


async def test_memory_agent_rejects_secrets_and_invalid_inputs(client, seeded) -> None:
    conversation_id = await _conversation(client)
    secret_content = await _propose(client, conversation_id, "my key is sk-secret-value123")
    assert secret_content.status_code == 400
    assert "sk-secret-value123" not in secret_content.text
    secret_structured = await _propose(
        client,
        conversation_id,
        "valid content",
        structured_value={"access_token": "sk-secret-value123"},
    )
    assert secret_structured.status_code == 400
    assert "sk-secret-value123" not in secret_structured.text
    blank_content = await _propose(client, conversation_id, "   ")
    assert blank_content.status_code == 400
    bad_source = await _propose(
        client, conversation_id, "valid", source_message_id="missing-message"
    )
    assert bad_source.status_code == 400
    bad_type = await _propose(client, conversation_id, "valid", memory_type="bogus")
    assert bad_type.status_code == 422
    bad_importance = await _propose(client, conversation_id, "valid", importance=9)
    assert bad_importance.status_code == 422
    bad_confidence = await _propose(client, conversation_id, "valid", confidence=2.0)
    assert bad_confidence.status_code == 422
    events = await audit_events(seeded.database, action="memory.record.propose")
    assert events == []
