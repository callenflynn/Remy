from __future__ import annotations

import pytest
from sqlalchemy import func, select

from src.api.audit import AuditUnavailable
from src.api.errors import InvalidRequest
from src.api.models import Conversation, Message
from src.api.policy import PolicyDenied, authorize_delegation
from src.memory import service as memory_service
from src.memory.service import MemoryService
from tests.support import (
    audit_events,
    auth,
    create_conversation_with_message,
    metadata,
    principal_for,
)


async def _grant(
    client, seeded, capability: str, resource_scope: str
) -> dict:
    response = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": capability,
            "resource_scope": resource_scope,
            "reason": "test access",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_rank_two_cannot_list_search_summarize_export_or_write_memory(
    client, seeded
) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "secret apple note"
    )
    headers = auth("public-secret")
    checks = [
        client.get("/v1/memory/conversations", headers=headers),
        client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=headers
        ),
        client.get("/v1/memory/search?q=apple", headers=headers),
        client.get(
            f"/v1/memory/conversations/{conversation_id}/summary", headers=headers
        ),
        client.get(
            f"/v1/memory/conversations/{conversation_id}/export", headers=headers
        ),
        client.post(
            f"/v1/memory/conversations/{conversation_id}/messages",
            json={"role": "user", "content": "hello"},
            headers=headers,
        ),
        client.post(
            "/v1/memory/conversations", json={"title": "Mine"}, headers=headers
        ),
    ]
    for check in checks:
        response = await check
        assert response.status_code == 403, response.text
    denied = await audit_events(
        seeded.database, actor_id=seeded.public_id, decision="denied"
    )
    assert len(denied) >= len(checks)


async def test_rank_one_without_grant_cannot_access_memory(client, seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "secret apple note"
    )
    headers = auth("friend-secret")
    for response in (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=headers
        ),
        await client.get("/v1/memory/search?q=apple", headers=headers),
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/summary", headers=headers
        ),
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/export", headers=headers
        ),
        await client.get("/v1/memory/conversations", headers=headers),
    ):
        assert response.status_code == 403, response.text


async def test_rank_one_receives_only_explicitly_scoped_memory_and_cannot_escalate(
    client, seeded
) -> None:
    allowed_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Allowed", "apple shared note"
    )
    hidden_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Hidden", "banana private note"
    )
    await _grant(client, seeded, "memory:read", f"conversation:{allowed_id}")
    headers = auth("friend-secret")

    messages = await client.get(
        f"/v1/memory/conversations/{allowed_id}/messages", headers=headers
    )
    assert messages.status_code == 200
    assert messages.json()[0]["content"] == "apple shared note"

    hidden_messages = await client.get(
        f"/v1/memory/conversations/{hidden_id}/messages", headers=headers
    )
    assert hidden_messages.status_code == 403
    assert "banana private note" not in hidden_messages.text
    assert "message_count" not in hidden_messages.text

    listing = await client.get("/v1/memory/conversations", headers=headers)
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [allowed_id]

    search_shared = await client.get("/v1/memory/search?q=apple", headers=headers)
    assert search_shared.status_code == 200
    assert [item["content"] for item in search_shared.json()] == ["apple shared note"]

    search_hidden = await client.get("/v1/memory/search?q=banana", headers=headers)
    assert search_hidden.status_code == 200
    assert search_hidden.json() == []

    summary = await client.get(
        f"/v1/memory/conversations/{allowed_id}/summary", headers=headers
    )
    assert summary.status_code == 200
    assert "apple shared note" in summary.json()["summary"]
    assert "banana private note" not in summary.json()["summary"]

    hidden_summary = await client.get(
        f"/v1/memory/conversations/{hidden_id}/summary", headers=headers
    )
    assert hidden_summary.status_code == 403
    assert "banana private note" not in hidden_summary.text
    assert "message_count" not in hidden_summary.text
    hidden_export = await client.get(
        f"/v1/memory/conversations/{hidden_id}/export", headers=headers
    )
    assert hidden_export.status_code == 403
    assert "banana private note" not in hidden_export.text
    assert "message_count" not in hidden_export.text

    exported = await client.get(
        f"/v1/memory/conversations/{allowed_id}/export", headers=headers
    )
    assert exported.status_code == 200
    exported_messages = exported.json()["messages"]
    assert [item["content"] for item in exported_messages] == ["apple shared note"]
    assert exported_messages[0]["provenance"] == "stated"
    assert exported_messages[0]["source"] == "chat"
    assert exported_messages[0]["observed_at"]

    # A searched result from another conversation is still denied by scope.
    assert (
        await client.get(
            f"/v1/memory/search?q=banana&conversation_id={hidden_id}", headers=headers
        )
    ).status_code == 403


async def test_memory_writes_record_actor_and_provenance(client, seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Shared", "initial"
    )
    headers = auth("friend-secret")
    denied = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "unapproved"},
        headers=headers,
    )
    assert denied.status_code == 403

    await _grant(client, seeded, "memory:write", f"conversation:{conversation_id}")
    created = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={
            "role": "user",
            "content": "friend statement",
            "provenance": "inferred",
            "source": "connector",
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["actor_person_id"] == seeded.trusted_id
    assert body["provenance"] == "inferred"
    assert body["source"] == "connector"

    owner_view = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages",
        headers=auth("owner-secret"),
    )
    assert owner_view.status_code == 200
    assert owner_view.json()[-1]["actor_person_id"] == seeded.trusted_id


async def test_revoking_grant_removes_access_and_is_audited(client, seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "secret"
    )
    grant = await _grant(client, seeded, "memory:read", f"conversation:{conversation_id}")
    headers = auth("friend-secret")
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=headers
        )
    ).status_code == 200

    response = await client.post(
        f"/v1/grants/{grant['id']}/revoke",
        json={"reason": "no longer needed"},
        headers=auth("owner-secret"),
    )
    assert response.status_code == 200
    assert response.json()["revoked_at"] is not None

    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=headers
        )
    ).status_code == 403
    revocations = await audit_events(seeded.database, action="grant.revoke")
    assert len(revocations) == 1


async def test_delegated_principal_cannot_use_memory_access(seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "secret"
    )
    owner = await principal_for(seeded.database, seeded.settings, "owner-secret")
    async with seeded.database.Session() as session:
        delegated = await authorize_delegation(session, owner, requested_rank=2)
        with pytest.raises(PolicyDenied):
            await MemoryService().list_messages(session, delegated, conversation_id)


async def test_memory_storage_failure_fails_closed(client, seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "secret"
    )
    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE messages")
    response = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages",
        headers=auth("owner-secret"),
    )
    assert response.status_code == 503


async def test_missing_policy_storage_denies_rank_one(client, seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "secret"
    )
    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE trust_grants")
    response = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages",
        headers=auth("friend-secret"),
    )
    assert response.status_code == 503
    collection = await client.get(
        "/v1/memory/conversations", headers=auth("friend-secret")
    )
    assert collection.status_code == 503


async def test_rank_one_can_create_conversation_only_with_person_write_grant(
    client, seeded
) -> None:
    headers = auth("friend-secret")
    denied = await client.post(
        "/v1/memory/conversations", json={"title": "No grant"}, headers=headers
    )
    assert denied.status_code == 403
    await _grant(client, seeded, "memory:write", f"person:{seeded.trusted_id}")
    created = await client.post(
        "/v1/memory/conversations", json={"title": "My notes"}, headers=headers
    )
    assert created.status_code == 201, created.text
    assert created.json()["owner_person_id"] == seeded.trusted_id
    assert created.json()["title"] == "My notes"
    conversation_id = created.json()["id"]

    # Ownership alone does not bypass the read-grant requirement.
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=headers
        )
    ).status_code == 403
    await _grant(client, seeded, "memory:read", f"conversation:{conversation_id}")
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=headers
        )
    ).status_code == 200


async def test_memory_mutations_emit_separate_content_free_audit_events(
    client, seeded
) -> None:
    created = await client.post(
        "/v1/memory/conversations",
        json={"title": "Private title marker"},
        headers=auth("owner-secret"),
    )
    assert created.status_code == 201
    conversation_id = created.json()["id"]
    appended = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "private content marker"},
        headers=auth("owner-secret"),
    )
    assert appended.status_code == 201
    message_id = appended.json()["id"]

    conversation_events = await audit_events(
        seeded.database, action="memory.conversation.create"
    )
    message_events = await audit_events(
        seeded.database, action="memory.message.append"
    )
    assert len(conversation_events) == 1
    assert len(message_events) == 1
    assert metadata(conversation_events[0])["conversation_id"] == conversation_id
    message_data = metadata(message_events[0])
    assert message_data["message_id"] == message_id
    assert message_data["conversation_id"] == conversation_id
    assert message_data["actor_person_id"] == seeded.owner_id
    assert message_data["provenance"] == "stated"
    for event in (conversation_events[0], message_events[0]):
        assert "private title marker" not in (event.metadata_json or "")
        assert "private content marker" not in (event.metadata_json or "")
        assert "private content marker" not in event.reason
    create_auth_events = await audit_events(
        seeded.database, action="memory.create"
    )
    write_auth_events = await audit_events(
        seeded.database, action="memory.write"
    )
    assert len(create_auth_events) == 1
    assert len(write_auth_events) == 1


async def test_rank_one_cannot_append_system_or_assistant_messages(
    client, seeded
) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Shared", "initial"
    )
    await _grant(client, seeded, "memory:write", f"conversation:{conversation_id}")
    friend_headers = auth("friend-secret")
    for role in ("system", "assistant"):
        denied = await client.post(
            f"/v1/memory/conversations/{conversation_id}/messages",
            json={"role": role, "content": "instruction injection"},
            headers=friend_headers,
        )
        assert denied.status_code == 403
        assert "instruction injection" not in denied.text
    allowed = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "friend note"},
        headers=friend_headers,
    )
    assert allowed.status_code == 201, allowed.text

    owner_system = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "system", "content": "owner instruction"},
        headers=auth("owner-secret"),
    )
    assert owner_system.status_code == 201, owner_system.text

    denied_events = await audit_events(
        seeded.database, action="memory.write", decision="denied"
    )
    assert any(
        "non-user memory messages" in event.reason for event in denied_events
    )


async def test_memory_api_rejects_blank_memory_inputs(client, seeded) -> None:
    blank_title = await client.post(
        "/v1/memory/conversations",
        json={"title": "   "},
        headers=auth("owner-secret"),
    )
    assert blank_title.status_code == 400

    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "note"
    )
    blank_content = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "   "},
        headers=auth("owner-secret"),
    )
    assert blank_content.status_code == 400
    blank_source = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "valid", "source": "   "},
        headers=auth("owner-secret"),
    )
    assert blank_source.status_code == 400


async def test_memory_service_validates_inputs_without_routes(seeded) -> None:
    owner = await principal_for(seeded.database, seeded.settings, "owner-secret")
    service = MemoryService()
    async with seeded.database.Session() as session:
        with pytest.raises(InvalidRequest):
            await service.create_conversation(session, owner, title="   ")
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Private", "note"
    )
    malformed_writes = [
        {"role": "not-a-role", "content": "valid"},
        {"role": "user", "content": "   "},
        {"role": "user", "content": "valid", "provenance": "bogus"},
        {"role": "user", "content": "valid", "source": "   "},
    ]
    async with seeded.database.Session() as session:
        for kwargs in malformed_writes:
            with pytest.raises(InvalidRequest):
                await service.append_message(
                    session, owner, conversation_id, **kwargs
                )


async def test_owner_memory_access_is_restricted_to_owned_conversations(
    client, seeded
) -> None:
    owner_conversation, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Owner notes", "owner marker"
    )
    friend_conversation, _ = await create_conversation_with_message(
        seeded.database, seeded.trusted_id, "Friend notes", "friend marker"
    )
    owner_headers = auth("owner-secret")

    assert (
        await client.get(
            f"/v1/memory/conversations/{owner_conversation}/messages",
            headers=owner_headers,
        )
    ).status_code == 200

    for path in (
        f"/v1/memory/conversations/{friend_conversation}/messages",
        f"/v1/memory/conversations/{friend_conversation}/summary",
        f"/v1/memory/conversations/{friend_conversation}/export",
    ):
        denied = await client.get(path, headers=owner_headers)
        assert denied.status_code == 403
        assert "friend marker" not in denied.text

    listing = await client.get("/v1/memory/conversations", headers=owner_headers)
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [owner_conversation]

    search = await client.get("/v1/memory/search?q=marker", headers=owner_headers)
    assert search.status_code == 200
    assert [item["content"] for item in search.json()] == ["owner marker"]

    denied_write = await client.post(
        f"/v1/memory/conversations/{friend_conversation}/messages",
        json={"role": "user", "content": "owner intrusion"},
        headers=owner_headers,
    )
    assert denied_write.status_code == 403
    denied_events = await audit_events(
        seeded.database, actor_id=seeded.owner_id, decision="denied"
    )
    assert any(
        event.action == "memory.read" and friend_conversation in event.resource
        for event in denied_events
    )


async def test_memory_audit_failure_rolls_back_mutation(
    client, seeded, monkeypatch
) -> None:
    created = await client.post(
        "/v1/memory/conversations",
        json={"title": "Existing"},
        headers=auth("owner-secret"),
    )
    assert created.status_code == 201
    conversation_id = created.json()["id"]

    async def fail_audit(*args, **kwargs):
        raise AuditUnavailable(
            "The audit service is unavailable; the action was not authorized."
        )

    monkeypatch.setattr(memory_service, "add_audit_event", fail_audit)
    blocked_message = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "must not persist"},
        headers=auth("owner-secret"),
    )
    assert blocked_message.status_code == 503
    blocked_conversation = await client.post(
        "/v1/memory/conversations",
        json={"title": "must not persist"},
        headers=auth("owner-secret"),
    )
    assert blocked_conversation.status_code == 503

    async with seeded.database.Session() as session:
        conversation_count = await session.scalar(
            select(func.count()).select_from(Conversation)
        )
        message_count = await session.scalar(select(func.count()).select_from(Message))
    assert conversation_count == 1
    assert message_count == 0
