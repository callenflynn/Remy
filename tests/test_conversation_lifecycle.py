from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from src.api.models import Conversation, ConversationShare, utc_now
from tests.support import audit_events, auth, create_conversation_with_message, metadata


async def _grant(client, seeded, capability: str, scope: str) -> str:
    response = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": capability,
            "resource_scope": scope,
            "reason": "conversation lifecycle test",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_conversation_rename_archive_restore_and_delete(client, seeded) -> None:
    created = await client.post(
        "/v1/memory/conversations",
        json={"title": "Original title"},
        headers=auth("owner-secret"),
    )
    assert created.status_code == 201
    conversation_id = created.json()["id"]
    owner = auth("owner-secret")

    renamed = await client.patch(
        f"/v1/memory/conversations/{conversation_id}",
        json={"title": "Renamed conversation"},
        headers=owner,
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "Renamed conversation"
    rename_events = await audit_events(seeded.database, action="memory.conversation.rename")
    assert len(rename_events) == 1
    assert "Renamed conversation" not in (rename_events[0].metadata_json or "")

    archive_command = await client.post(
        f"/v1/memory/conversations/{conversation_id}/archive", headers=owner
    )
    assert archive_command.status_code == 200
    assert archive_command.json()["archived_at"] is not None
    active_list = await client.get("/v1/memory/conversations", headers=owner)
    assert conversation_id not in {item["id"] for item in active_list.json()}
    archived_list = await client.get(
        "/v1/memory/conversations?include_archived=true", headers=owner
    )
    assert conversation_id in {item["id"] for item in archived_list.json()}
    restored = await client.post(
        f"/v1/memory/conversations/{conversation_id}/restore", headers=owner
    )
    assert restored.status_code == 200
    assert restored.json()["archived_at"] is None
    restore_again = await client.post(
        f"/v1/memory/conversations/{conversation_id}/restore", headers=owner
    )
    assert restore_again.status_code == 400

    for token in ("friend-secret", "public-secret"):
        denied = await client.patch(
            f"/v1/memory/conversations/{conversation_id}",
            json={"title": "Hijacked"},
            headers=auth(token),
        )
        assert denied.status_code == 403
        assert (
            await client.post(
                f"/v1/memory/conversations/{conversation_id}/archive",
                headers=auth(token),
            )
        ).status_code == 403
        assert (
            await client.delete(
                f"/v1/memory/conversations/{conversation_id}", headers=auth(token)
            )
        ).status_code == 403

    deleted = await client.delete(
        f"/v1/memory/conversations/{conversation_id}", headers=owner
    )
    assert deleted.status_code == 204
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=owner
        )
    ).status_code == 404
    after_delete_list = await client.get(
        "/v1/memory/conversations?include_archived=true", headers=owner
    )
    assert conversation_id not in {item["id"] for item in after_delete_list.json()}
    async with seeded.database.Session() as session:
        conversation = await session.get(Conversation, conversation_id)
    assert conversation is not None
    assert conversation.deleted_at is not None


async def test_shared_conversation_cannot_be_renamed_or_deleted_by_owner(
    client, seeded
) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.trusted_id, "Friend notes", "friend content"
    )
    await _grant(client, seeded, "memory:write", f"conversation:{conversation_id}")
    shared = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={"access_level": "write", "reason": "share for lifecycle test"},
        headers=auth("friend-secret"),
    )
    assert shared.status_code == 201, shared.text
    owner = auth("owner-secret")
    # The owner can write messages through a write share, but ownership-only
    # conversation lifecycle actions remain restricted to the conversation owner.
    appended = await client.post(
        f"/v1/memory/conversations/{conversation_id}/messages",
        json={"role": "user", "content": "owner shared write"},
        headers=owner,
    )
    assert appended.status_code == 201, appended.text
    assert (
        await client.patch(
            f"/v1/memory/conversations/{conversation_id}",
            json={"title": "Owner rename"},
            headers=owner,
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"/v1/memory/conversations/{conversation_id}", headers=owner
        )
    ).status_code == 403


async def test_conversation_share_expiry_and_recipient_rules(client, seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.trusted_id, "Friend notes", "expiring content"
    )
    await _grant(client, seeded, "memory:write", f"conversation:{conversation_id}")
    friend = auth("friend-secret")
    owner = auth("owner-secret")

    shared = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={
            "access_level": "read",
            "reason": "temporary access",
            "expires_in_seconds": 120,
        },
        headers=friend,
    )
    assert shared.status_code == 201, shared.text
    share_body = shared.json()
    assert share_body["shared_with_person_id"] == seeded.owner_id
    assert share_body["scope"] == "conversation"
    assert share_body["expires_at"] is not None
    share_events = await audit_events(seeded.database, action="conversation.share")
    assert len(share_events) == 1
    share_data = metadata(share_events[0])
    def _utc(value: str) -> datetime:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)

    assert _utc(share_data["expires_at"]) == _utc(share_body["expires_at"])
    assert share_data["scope"] == "conversation"

    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages", headers=owner
        )
    ).status_code == 200

    async with seeded.database.Session() as session:
        share = await session.scalar(
            select(ConversationShare).where(ConversationShare.id == share_body["id"])
        )
        assert share is not None
        share.expires_at = utc_now() - timedelta(seconds=1)
        await session.commit()

    for path in (
        f"/v1/memory/conversations/{conversation_id}/messages",
        f"/v1/memory/conversations/{conversation_id}/summary",
        f"/v1/memory/conversations/{conversation_id}/export",
    ):
        denied = await client.get(path, headers=owner)
        assert denied.status_code == 403, denied.text
        assert "expiring content" not in denied.text
    listing = await client.get("/v1/memory/conversations", headers=owner)
    assert conversation_id not in {item["id"] for item in listing.json()}
    search = await client.get("/v1/memory/search?q=expiring", headers=owner)
    assert search.status_code == 200
    assert search.json() == []

    invalid_expiry = await client.post(
        f"/v1/memory/conversations/{conversation_id}/shares",
        json={"access_level": "read", "reason": "bad expiry", "expires_in_seconds": 5},
        headers=friend,
    )
    assert invalid_expiry.status_code == 422

    owner_conversation = await client.post(
        "/v1/memory/conversations",
        json={"title": "Owner shared conversation"},
        headers=owner,
    )
    assert owner_conversation.status_code == 201
    owner_conversation_id = owner_conversation.json()["id"]
    public_recipient = await client.post(
        f"/v1/memory/conversations/{owner_conversation_id}/shares",
        json={
            "access_level": "read",
            "reason": "bad recipient",
            "recipient_person_id": seeded.public_id,
        },
        headers=owner,
    )
    assert public_recipient.status_code == 400
    missing_recipient = await client.post(
        f"/v1/memory/conversations/{owner_conversation_id}/shares",
        json={
            "access_level": "read",
            "reason": "missing recipient",
            "recipient_person_id": "missing-person",
        },
        headers=owner,
    )
    assert missing_recipient.status_code == 404
    explicit_friend = await client.post(
        f"/v1/memory/conversations/{owner_conversation_id}/shares",
        json={
            "access_level": "read",
            "reason": "explicit recipient",
            "recipient_person_id": seeded.trusted_id,
        },
        headers=owner,
    )
    assert explicit_friend.status_code == 201, explicit_friend.text
    assert explicit_friend.json()["shared_with_person_id"] == seeded.trusted_id
    # A share does not bypass grants: the recipient still needs an explicit grant.
    assert (
        await client.get(
            f"/v1/memory/conversations/{owner_conversation_id}/messages",
            headers=friend,
        )
    ).status_code == 403
