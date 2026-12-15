from __future__ import annotations

from src.api.models import Person, TrustGrant
from tests.support import audit_events, auth, create_conversation_with_message, metadata


async def test_non_owner_cannot_administer_profiles_grants_or_ranks(client, seeded) -> None:
    headers = auth("friend-secret")
    profile = await client.post(
        "/v1/profiles", json={"name": "Helper"}, headers=headers
    )
    assert profile.status_code == 403
    listing = await client.get("/v1/profiles", headers=headers)
    assert listing.status_code == 403
    grant = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": "calendar",
            "resource_scope": "calendar:primary",
            "reason": "should fail",
        },
        headers=headers,
    )
    assert grant.status_code == 403
    rank = await client.post(
        f"/v1/people/{seeded.public_id}/rank",
        json={"rank": 1, "reason": "should fail"},
        headers=headers,
    )
    assert rank.status_code == 403
    revoke = await client.post(
        f"/v1/people/{seeded.public_id}/revoke",
        json={"reason": "should fail"},
        headers=headers,
    )
    assert revoke.status_code == 403
    create_person = await client.post(
        "/v1/people",
        json={"subject_id": "should-not-exist", "trust_rank": 1},
        headers=headers,
    )
    assert create_person.status_code == 403
    people = await client.get("/v1/people", headers=headers)
    assert people.status_code == 403
    denied = await audit_events(
        seeded.database, actor_id=seeded.trusted_id, decision="denied"
    )
    assert len(denied) >= 7


async def test_owner_can_create_and_list_agent_profiles(client, seeded) -> None:
    response = await client.post(
        "/v1/profiles",
        json={
            "name": "Remy",
            "owner_person_id": seeded.owner_id,
            "settings": {"model": "configured-by-owner"},
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    profile = response.json()
    assert profile["owner_person_id"] == seeded.owner_id
    assert profile["name"] == "Remy"
    assert profile["settings"] == {"model": "configured-by-owner"}
    assert profile["lifecycle_state"] == "active"

    listing = await client.get("/v1/profiles", headers=auth("owner-secret"))
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [profile["id"]]
    events = await audit_events(seeded.database, action="profile.create")
    assert any(event.decision == "allowed" for event in events)

    denied_update = await client.patch(
        f"/v1/profiles/{profile['id']}",
        json={"name": "Hijacked"},
        headers=auth("friend-secret"),
    )
    assert denied_update.status_code == 403
    updated = await client.patch(
        f"/v1/profiles/{profile['id']}",
        json={"name": "Remy Two", "lifecycle_state": "disabled"},
        headers=auth("owner-secret"),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Remy Two"
    assert updated.json()["lifecycle_state"] == "disabled"
    denied_update_events = await audit_events(
        seeded.database, action="profile.update.authorize", decision="denied"
    )
    assert any(event.actor_id == seeded.trusted_id for event in denied_update_events)
    update_events = await audit_events(seeded.database, action="profile.update")
    assert len(update_events) == 1
    assert "changed" in metadata(update_events[0])


async def test_grant_create_revoke_and_rank_change_are_audited(client, seeded) -> None:
    conversation_id, _ = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Shared", "note"
    )
    created = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": "memory:read",
            "resource_scope": f"conversation:{conversation_id}",
            "reason": "shared planning",
        },
        headers=auth("owner-secret"),
    )
    assert created.status_code == 201, created.text
    grant = created.json()
    assert grant["created_audit_event_id"] is not None
    second = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": "calendar",
            "resource_scope": "calendar:primary",
            "reason": "shared calendar",
        },
        headers=auth("owner-secret"),
    )
    assert second.status_code == 201
    second_grant_id = second.json()["id"]
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages",
            headers=auth("friend-secret"),
        )
    ).status_code == 200

    rank_change = await client.post(
        f"/v1/people/{seeded.trusted_id}/rank",
        json={"rank": 2, "reason": "demoted"},
        headers=auth("owner-secret"),
    )
    assert rank_change.status_code == 200, rank_change.text
    assert rank_change.json()["trust_rank"] == 2

    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages",
            headers=auth("friend-secret"),
        )
    ).status_code == 403
    events = await audit_events(seeded.database, action="identity.rank_change")
    assert len(events) == 1
    data = metadata(events[0])
    assert data["old_rank"] == 1
    assert data["new_rank"] == 2
    assert set(data["revoked_grant_ids"]) == {grant["id"], second_grant_id}

    auto_revoked = await audit_events(seeded.database, action="grant.revoke")
    assert len(auto_revoked) == 2
    assert all(metadata(event)["auto_demotion"] is True for event in auto_revoked)

    promoted = await client.post(
        f"/v1/people/{seeded.trusted_id}/rank",
        json={"rank": 1, "reason": "trusted again"},
        headers=auth("owner-secret"),
    )
    assert promoted.status_code == 200
    # Old grant stays revoked after re-promotion.
    assert (
        await client.get(
            f"/v1/memory/conversations/{conversation_id}/messages",
            headers=auth("friend-secret"),
        )
    ).status_code == 403

    async with seeded.database.Session() as session:
        stored = await session.get(TrustGrant, grant["id"])
        assert stored is not None
        assert stored.revoked_at is not None


async def test_owner_cannot_change_own_rank_or_revoke_owner(client, seeded) -> None:
    own_rank = await client.post(
        f"/v1/people/{seeded.owner_id}/rank",
        json={"rank": 1, "reason": "attempt"},
        headers=auth("owner-secret"),
    )
    assert own_rank.status_code == 400
    own_revoke = await client.post(
        f"/v1/people/{seeded.owner_id}/revoke",
        json={"reason": "attempt"},
        headers=auth("owner-secret"),
    )
    assert own_revoke.status_code == 400


async def test_revoked_person_is_denied_and_audited(client, seeded) -> None:
    response = await client.post(
        f"/v1/people/{seeded.trusted_id}/revoke",
        json={"reason": "compromised"},
        headers=auth("owner-secret"),
    )
    assert response.status_code == 200
    assert response.json()["is_active"] is False

    denied = await client.post(
        "/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth("friend-secret"),
    )
    assert denied.status_code == 403
    events = await audit_events(seeded.database, action="identity.revoke")
    assert len(events) == 1
    auth_denied = await audit_events(seeded.database, action="authenticate", decision="denied")
    assert len(auth_denied) == 1


async def test_external_identity_link_is_explicit_and_unique(client, seeded) -> None:
    response = await client.post(
        f"/v1/people/{seeded.trusted_id}/external-identities",
        json={"connector": "discord", "external_id": "123456"},
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201
    assert response.json()["person_id"] == seeded.trusted_id
    duplicate = await client.post(
        f"/v1/people/{seeded.public_id}/external-identities",
        json={"connector": "discord", "external_id": "123456"},
        headers=auth("owner-secret"),
    )
    assert duplicate.status_code == 400
    non_owner = await client.post(
        f"/v1/people/{seeded.trusted_id}/external-identities",
        json={"connector": "telegram", "external_id": "999"},
        headers=auth("friend-secret"),
    )
    assert non_owner.status_code == 403
    async with seeded.database.Session() as session:
        person = await session.get(Person, seeded.trusted_id)
        assert person is not None
        assert person.trust_rank == 1


async def test_owner_provisions_people_and_audit_outage_blocks_mutation(
    client, seeded
) -> None:
    created = await client.post(
        "/v1/people",
        json={"subject_id": "new-friend", "trust_rank": 1},
        headers=auth("owner-secret"),
    )
    assert created.status_code == 201, created.text
    person = created.json()
    assert person["subject_id"] == "new-friend"
    assert person["trust_rank"] == 1
    assert person["is_active"] is True

    duplicate = await client.post(
        "/v1/people",
        json={"subject_id": "new-friend", "trust_rank": 1},
        headers=auth("owner-secret"),
    )
    assert duplicate.status_code == 400
    owner_rank = await client.post(
        "/v1/people",
        json={"subject_id": "another-owner", "trust_rank": 0},
        headers=auth("owner-secret"),
    )
    assert owner_rank.status_code == 422
    listing = await client.get("/v1/people", headers=auth("owner-secret"))
    assert listing.status_code == 200
    assert person["id"] in {item["id"] for item in listing.json()}
    events = await audit_events(seeded.database, action="identity.create")
    assert len(events) == 1
    assert metadata(events[0])["subject_id"] == "new-friend"

    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE audit_events")
    blocked = await client.post(
        "/v1/profiles",
        json={"name": "Should not persist"},
        headers=auth("owner-secret"),
    )
    assert blocked.status_code == 503
    from sqlalchemy import select

    from src.api.models import AgentProfile

    async with seeded.database.Session() as session:
        result = await session.execute(select(AgentProfile))
        assert result.scalars().all() == []
