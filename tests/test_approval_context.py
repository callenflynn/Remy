from __future__ import annotations

from sqlalchemy import select

from src.api.models import Approval
from tests.support import audit_events, auth


async def _request_approval(client, headers: dict[str, str], **extra):
    payload = {
        "action": "terminal.execute",
        "resource": "terminal:vm",
        "parameters": {"target": "vm", "command_hash": "hash-context"},
        "reason": "needs review",
    }
    payload.update(extra)
    return await client.post("/v1/approvals", json=payload, headers=headers)


async def test_requester_cannot_approve_or_deny_own_request(client, seeded) -> None:
    created = await _request_approval(client, auth("owner-secret"))
    assert created.status_code == 201, created.text
    approval_id = created.json()["id"]

    approve = await client.post(
        f"/v1/approvals/{approval_id}/approve",
        json={"reason": "self approval"},
        headers=auth("owner-secret"),
    )
    assert approve.status_code == 403
    assert "own approval" in approve.json()["detail"]

    deny = await client.post(
        f"/v1/approvals/{approval_id}/deny",
        json={"reason": "self denial"},
        headers=auth("owner-secret"),
    )
    assert deny.status_code == 403

    async with seeded.database.Session() as session:
        stored = await session.scalar(select(Approval).where(Approval.id == approval_id))
    assert stored is not None
    assert stored.status == "pending"
    assert stored.decided_at is None

    denied = await audit_events(seeded.database, decision="denied")
    assert any(
        event.action == "approval.approve" and event.actor_id == seeded.owner_id
        for event in denied
    )
    assert any(
        event.action == "approval.deny" and event.actor_id == seeded.owner_id
        for event in denied
    )


async def test_approval_inspection_visibility(client, seeded) -> None:
    owner_created = await _request_approval(client, auth("owner-secret"))
    assert owner_created.status_code == 201
    owner_approval_id = owner_created.json()["id"]

    owner_inspect = await client.get(
        f"/v1/approvals/{owner_approval_id}", headers=auth("owner-secret")
    )
    assert owner_inspect.status_code == 200
    assert owner_inspect.json()["id"] == owner_approval_id

    for token in ("friend-secret", "public-secret"):
        denied = await client.get(
            f"/v1/approvals/{owner_approval_id}", headers=auth(token)
        )
        assert denied.status_code == 403

    friend_created = await _request_approval(client, auth("friend-secret"))
    assert friend_created.status_code == 201
    friend_approval_id = friend_created.json()["id"]

    own_inspect = await client.get(
        f"/v1/approvals/{friend_approval_id}", headers=auth("friend-secret")
    )
    assert own_inspect.status_code == 200
    owner_views_friend = await client.get(
        f"/v1/approvals/{friend_approval_id}", headers=auth("owner-secret")
    )
    assert owner_views_friend.status_code == 200
    public_denied = await client.get(
        f"/v1/approvals/{friend_approval_id}", headers=auth("public-secret")
    )
    assert public_denied.status_code == 403

    missing_owner = await client.get(
        "/v1/approvals/missing-approval", headers=auth("owner-secret")
    )
    assert missing_owner.status_code == 404
    missing_other = await client.get(
        "/v1/approvals/missing-approval", headers=auth("friend-secret")
    )
    assert missing_other.status_code == 403

    friend_list = await client.get("/v1/approvals", headers=auth("friend-secret"))
    assert friend_list.status_code == 403


async def test_approval_context_fields_and_audit_references(client, seeded) -> None:
    created = await _request_approval(
        client,
        auth("owner-secret"),
        request_id="request-123",
        conversation_id="conversation-123",
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["request_id"] == "request-123"
    assert body["conversation_id"] == "conversation-123"
    assert body["created_audit_event_id"] is not None
    assert body["side_effects"]

    other = await _request_approval(
        client,
        auth("owner-secret"),
        request_id="request-456",
        conversation_id="conversation-456",
    )
    assert other.status_code == 201
    filtered = await client.get(
        "/v1/approvals?conversation_id=conversation-123",
        headers=auth("owner-secret"),
    )
    assert filtered.status_code == 200
    assert [item["id"] for item in filtered.json()] == [body["id"]]

    friend_created = await _request_approval(
        client, auth("friend-secret"), conversation_id="conversation-789"
    )
    assert friend_created.status_code == 201
    friend_body = friend_created.json()
    approved = await client.post(
        f"/v1/approvals/{friend_body['id']}/approve",
        json={"reason": "reviewed"},
        headers=auth("owner-secret"),
    )
    assert approved.status_code == 200, approved.text
    decided = approved.json()
    assert decided["decided_by_person_id"] == seeded.owner_id
    assert decided["decided_audit_event_id"] is not None
    assert decided["decided_audit_event_id"] != friend_body["created_audit_event_id"]

    bad_request = await _request_approval(
        client, auth("owner-secret"), request_id="bad id with spaces"
    )
    assert bad_request.status_code == 400
    bad_conversation = await _request_approval(
        client, auth("owner-secret"), conversation_id="../other"
    )
    assert bad_conversation.status_code == 400
