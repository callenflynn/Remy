from __future__ import annotations

import pytest
from sqlalchemy import select

from src.api.audit import AuditUnavailable
from src.api.errors import InvalidRequest
from src.api.models import ConversationShare, Message, new_id, utc_now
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
    client, seeded, person_id: str, capability: str, resource_scope: str, token: str
) -> None:
    response = await client.post(
        "/v1/grants",
        json={
            "person_id": person_id,
            "capability": capability,
            "resource_scope": resource_scope,
            "reason": "test access",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text


async def test_owner_can_correct_delete_archive_and_restore_messages(
    client, seeded
) -> None:
    conversation_id, first_id = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Lifecycle", "private lifecycle marker"
    )
    owner_headers = auth("owner-secret")
    second = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "second archived marker"},
        headers=owner_headers,
    )
    assert second.status_code == 201
    second_id = second.json()["id"]

    corrected = await client.patch(
        f"/v1/memory/conversations/{conversation_id}/messages/{first_id}",
        json={"content": "corrected marker", "provenance": "stated", "source": "manual"},
        headers=owner_headers,
    )
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["content"] == "corrected marker"
    assert corrected.json()["source"] == "manual"
    assert corrected.json()["edited_at"] is not None

    archived = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages/{second_id}/archive",
        headers=owner_headers,
    )
    assert archived.status_code == 200
    assert archived.json()["archived_at"] is not None

    default_list = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages", headers=owner_headers
    )
    assert [item["id"] for item in default_list.json()] == [first_id]
    archived_list = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages?include_archived=true",
        headers=owner_headers,
    )
    assert [item["id"] for item in archived_list.json()] == [first_id, second_id]

    default_search = await client.get(
        "/v1/memory/search?q=archived", headers=owner_headers
    )
    assert default_search.json() == []
    archived_search = await client.get(
        "/v1/memory/search?q=archived&include_archived=true", headers=owner_headers
    )
    assert [item["id"] for item in archived_search.json()] == [second_id]

    summary = await client.get(
        f"/v1/memory/conversations/{conversation_id}/summary", headers=owner_headers
    )
    assert "second archived marker" not in summary.json()["summary"]
    assert "corrected marker" in summary.json()["summary"]

    exported = await client.get(
        f"/v1/memory/conversations/{conversation_id}/export", headers=owner_headers
    )
    assert [item["id"] for item in exported.json()["messages"]] == [
        first_id,
        second_id,
    ]

    restored = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages/{second_id}/restore",
        headers=owner_headers,
    )
    assert restored.status_code == 200
    assert restored.json()["archived_at"] is None
    restore_again = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages/{second_id}/restore",
        headers=owner_headers,
    )
    assert restore_again.status_code == 400

    deleted = await client.delete(
        f"/v1/memory/conversations/{conversation_id}/messages/{first_id}",
        headers=owner_headers,
    )
    assert deleted.status_code == 204
    after_delete = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages?include_archived=true",
        headers=owner_headers,
    )
    assert [item["id"] for item in after_delete.json()] == [second_id]
    deleted_search = await client.get(
        "/v1/memory/search?q=corrected&include_archived=true", headers=owner_headers
    )
    assert deleted_search.json() == []
    exported_after_delete = await client.get(
        f"/v1/memory/conversations/{conversation_id}/export", headers=owner_headers
    )
    assert [item["id"] for item in exported_after_delete.json()["messages"]] == [
        second_id
    ]
    assert (
        await client.delete(
            f"/v1/memory/conversations/{conversation_id}/messages/{first_id}",
            headers=owner_headers,
        )
    ).status_code == 404
    assert (
        await client.patch(
            f"/v1/memory/conversations/{conversation_id}/messages/{second_id}",
            json={},
            headers=owner_headers,
        )
    ).status_code == 400
    assert (
        await client.patch(
            f"/v1/memory/conversations/{conversation_id}/messages/{second_id}",
            json={"content": "   "},
            headers=owner_headers,
        )
    ).status_code == 400

    for action in (
        "memory.message.correct",
        "memory.message.archive",
        "memory.message.restore",
        "memory.message.delete",
    ):
        events = await audit_events(seeded.database, action=action)
        assert len(events) == 1
        assert "private lifecycle marker" not in (events[0].metadata_json or "")
        assert "corrected marker" not in (events[0].metadata_json or "")
        assert "second archived marker" not in (events[0].metadata_json or "")


async def test_non_owner_message_mutation_requires_authorship_or_ownership(
    client, seeded
) -> None:
    conversation_id = new_id()
    message_id = new_id()
    now = utc_now()
    async with seeded.database.Session() as session:
        from src.api.models import Conversation

        session.add(
            Conversation(
                id=conversation_id,
                owner_person_id=seeded.trusted_id,
                title="Friend conversation",
                created_at=now,
                updated_at=now,
            )
        )
        await session.flush()
        session.add(
            Message(
                id=message_id,
                conversation_id=conversation_id,
                actor_person_id=seeded.owner_id,
                role="user",
                content="owner authored",
                provenance="stated",
                source="chat",
                observed_at=now,
                created_at=now,
            )
        )
        await session.commit()
    await _grant(
        client,
        seeded,
        seeded.trusted_id,
        "memory:write",
        f"conversation:{conversation_id}",
        "friend-secret",
    )
    friend_headers = auth("friend-secret")
    denied = await client.patch(
        f"/v1/memory/conversations/{conversation_id}/messages/{message_id}",
        json={"content": "friend edit"},
        headers=friend_headers,
    )
    assert denied.status_code == 403
    assert "owner authored" not in denied.text

    friend_message = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "friend authored"},
        headers=friend_headers,
    )
    assert friend_message.status_code == 201
    allowed = await client.patch(
        f"/v1/memory/conversations/{conversation_id}/messages/{friend_message.json()['id']}",
        json={"content": "friend corrected"},
        headers=friend_headers,
    )
    assert allowed.status_code == 200, allowed.text

    denied_events = await audit_events(
        seeded.database, action="memory.correct", decision="denied"
    )
    assert len(denied_events) == 1
    assert metadata(denied_events[0])["memory_message_id"] == message_id


async def test_conversation_share_grants_and_revokes_owner_access(
    client, seeded
) -> None:
    conversation_id, message_id = await create_conversation_with_message(
        seeded.database, seeded.trusted_id, "Friend notes", "friend share marker"
    )
    await _grant(
        client,
        seeded,
        seeded.trusted_id,
        "memory:read",
        f"conversation:{conversation_id}",
        "friend-secret",
    )
    await _grant(
        client,
        seeded,
        seeded.trusted_id,
        "memory:write",
        f"conversation:{conversation_id}",
        "friend-secret",
    )
    friend_headers = auth("friend-secret")
    owner_headers = auth("owner-secret")

    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages",
            headers=owner_headers,
        )
    ).status_code == 403

    shared = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={"access_level": "read", "reason": "owner can review"},
        headers=friend_headers,
    )
    assert shared.status_code == 201, shared.text
    share_id = shared.json()["id"]
    assert shared.json()["shared_with_person_id"] == seeded.owner_id
    assert shared.json()["access_level"] == "read"

    duplicate = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={"access_level": "write", "reason": "duplicate"},
        headers=friend_headers,
    )
    assert duplicate.status_code == 400

    read_response = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages",
        headers=owner_headers,
    )
    assert read_response.status_code == 200, read_response.text
    assert read_response.json()[0]["content"] == "friend share marker"

    listing = await client.get("/v1/memory/conversations", headers=owner_headers)
    assert [item["id"] for item in listing.json()] == [conversation_id]
    search = await client.get(
        "/v1/memory/search?q=friend+share", headers=owner_headers
    )
    assert [item["content"] for item in search.json()] == ["friend share marker"]
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/summary",
            headers=owner_headers,
        )
    ).status_code == 200
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/export",
            headers=owner_headers,
        )
    ).status_code == 200

    denied_write = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "read-only intrusion"},
        headers=owner_headers,
    )
    assert denied_write.status_code == 403
    denied_edit = await client.patch(
        f"/v1/memory/conversations/{conversation_id}/messages/{message_id}",
        json={"content": "read-only edit"},
        headers=owner_headers,
    )
    assert denied_edit.status_code == 403

    revoked = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares/{share_id}/revoke",
        json={"reason": "review complete"},
        headers=friend_headers,
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked_at"] is not None
    after_revoke = await client.get(
        f"/v1/memory/conversations/{conversation_id}/messages",
        headers=owner_headers,
    )
    assert after_revoke.status_code == 403
    after_listing = await client.get("/v1/memory/conversations", headers=owner_headers)
    assert after_listing.json() == []
    after_search = await client.get(
        "/v1/memory/search?q=friend+share", headers=owner_headers
    )
    assert after_search.json() == []
    assert (
        await client.post(
            f"/v1/memory/conversations/{conversation_id}/shares/{share_id}/revoke",
            json={"reason": "again"},
            headers=friend_headers,
        )
    ).status_code == 404

    share_events = await audit_events(seeded.database, action="conversation.share")
    revoke_events = await audit_events(
        seeded.database, action="conversation.share.revoke"
    )
    assert len(share_events) == 1
    assert len(revoke_events) == 1
    share_data = metadata(share_events[0])
    assert share_data["share_id"] == share_id
    assert share_data["shared_with_person_id"] == seeded.owner_id
    assert "friend share marker" not in (share_events[0].metadata_json or "")
    assert metadata(revoke_events[0])["revoked_by_person_id"] == seeded.trusted_id


async def test_write_share_allows_owner_writes_and_respects_ownership(
    client, seeded
) -> None:
    conversation_id, message_id = await create_conversation_with_message(
        seeded.database, seeded.trusted_id, "Friend notes", "friend write marker"
    )
    friend_headers = auth("friend-secret")
    owner_headers = auth("owner-secret")
    await _grant(
        client,
        seeded,
        seeded.trusted_id,
        "memory:write",
        f"conversation:{conversation_id}",
        "friend-secret",
    )
    shared = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={"access_level": "write", "reason": "owner may edit"},
        headers=friend_headers,
    )
    assert shared.status_code == 201, shared.text

    owner_write = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "system", "content": "owner addition"},
        headers=owner_headers,
    )
    assert owner_write.status_code == 201, owner_write.text
    owner_correct = await client.patch(
        f"/v1/memory/conversations/{conversation_id}/messages/{message_id}",
        json={"content": "owner corrected friend message"},
        headers=owner_headers,
    )
    assert owner_correct.status_code == 200, owner_correct.text

    revoke = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares/{shared.json()['id']}/revoke",
        json={"reason": "done"},
        headers=friend_headers,
    )
    assert revoke.status_code == 200
    denied = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "after revoke"},
        headers=owner_headers,
    )
    assert denied.status_code == 403


async def test_sharing_requires_conversation_ownership_and_rejects_self(
    client, seeded
) -> None:
    owner_conversation, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Owner notes", "owner marker"
    )
    self_share = await client.post(
        f"/v1/memory/conversations/{owner_conversation}/shares",
        json={"access_level": "read", "reason": "self share"},
        headers=auth("owner-secret"),
    )
    assert self_share.status_code == 400

    await _grant(
        client,
        seeded,
        seeded.trusted_id,
        "memory:write",
        f"conversation:{owner_conversation}",
        "friend-secret",
    )
    not_owner = await client.post(
        f"/v1/memory/conversations/{owner_conversation}/shares",
        json={"access_level": "read", "reason": "not my conversation"},
        headers=auth("friend-secret"),
    )
    assert not_owner.status_code == 403

    friend_conversation, _ = await create_conversation_with_message(
        seeded.database, seeded.trusted_id, "Friend notes", "friend marker"
    )
    no_grant = await client.post(
        f"/v1/memory/conversations/{friend_conversation}/shares",
        json={"access_level": "read", "reason": "no grant"},
        headers=auth("friend-secret"),
    )
    assert no_grant.status_code == 403

    await _grant(
        client,
        seeded,
        seeded.trusted_id,
        "memory:write",
        f"conversation:{friend_conversation}",
        "friend-secret",
    )
    assert (
        await client.post(
            f"/v1/memory/conversations/{friend_conversation}/shares",
            json={"access_level": "invalid", "reason": "bad access"},
            headers=auth("friend-secret"),
        )
    ).status_code == 422
    assert (
        await client.post(
            f"/v1/memory/conversations/{friend_conversation}/shares",
            json={"access_level": "read", "reason": "   "},
            headers=auth("friend-secret"),
        )
    ).status_code == 400


async def test_sharing_fails_closed_without_active_owner_and_rolls_back_on_audit_failure(
    client, seeded, monkeypatch
) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.trusted_id, "Friend notes", "friend marker"
    )
    await _grant(
        client,
        seeded,
        seeded.trusted_id,
        "memory:write",
        f"conversation:{conversation_id}",
        "friend-secret",
    )
    friend_headers = auth("friend-secret")
    async with seeded.database.Session() as session:
        from src.api.models import Person

        owner = await session.get(Person, seeded.owner_id)
        assert owner is not None
        owner.is_active = False
        owner.revoked_at = utc_now()
        await session.commit()

    unavailable = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={"access_level": "read", "reason": "no owner"},
        headers=friend_headers,
    )
    assert unavailable.status_code == 403
    assert unavailable.json() == {
        "detail": "Rank 1 has no active grant for memory:write."
    }

    async with seeded.database.Session() as session:
        from src.api.models import Person

        owner = await session.get(Person, seeded.owner_id)
        assert owner is not None
        owner.is_active = True
        owner.revoked_at = None
        await session.commit()

    async def fail_audit(*args, **kwargs):
        raise AuditUnavailable(
            "The audit service is unavailable; the action was not authorized."
        )

    monkeypatch.setattr(memory_service, "add_audit_event", fail_audit)
    blocked = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={"access_level": "read", "reason": "must roll back"},
        headers=friend_headers,
    )
    assert blocked.status_code == 503
    async with seeded.database.Session() as session:
        shares = list((await session.execute(select(ConversationShare))).scalars())
    assert shares == []


async def test_memory_lifecycle_service_validates_inputs_and_audit_rollback(
    client, seeded, monkeypatch
) -> None:
    conversation_id, message_id = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Lifecycle", "service marker"
    )
    owner = await principal_for(seeded.database, seeded.settings, "owner-secret")
    service = MemoryService()
    async with seeded.database.Session() as session:
        with pytest.raises(InvalidRequest):
            await service.correct_message(session, owner, conversation_id, message_id)
        with pytest.raises(InvalidRequest):
            await service.correct_message(
                session, owner, conversation_id, message_id, content="   "
            )
        with pytest.raises(InvalidRequest):
            await service.share_conversation(
                session,
                owner,
                conversation_id,
                access_level="bogus",
                reason="bad",
            )

    async def fail_audit(*args, **kwargs):
        raise AuditUnavailable(
            "The audit service is unavailable; the action was not authorized."
        )

    monkeypatch.setattr(memory_service, "add_audit_event", fail_audit)
    blocked = await client.delete(
        f"/v1/memory/conversations/{conversation_id}/messages/{message_id}",
        headers=auth("owner-secret"),
    )
    assert blocked.status_code == 503
    async with seeded.database.Session() as session:
        message = await session.get(Message, message_id)
    assert message is not None
    assert message.deleted_at is None
