from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from src.api.models import Approval, utc_now
from tests.support import audit_events, auth, metadata


async def _request_approval(
    client, *, action: str, resource: str, parameters: dict, headers: dict
):
    return await client.post(
        "/v1/approvals",
        json={
            "action": action,
            "resource": resource,
            "parameters": parameters,
            "reason": "needs owner review",
        },
        headers=headers,
    )


async def _approve(client, approval_id: str, headers: dict):
    return await client.post(
        f"/v1/approvals/{approval_id}/approve",
        json={"reason": "reviewed"},
        headers=headers,
    )


async def test_non_owner_cannot_list_or_decide_approvals(client, seeded) -> None:
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm"},
        headers=auth("owner-secret"),
    )
    assert requested.status_code == 201, requested.text
    approval_id = requested.json()["id"]

    for headers in (auth("friend-secret"), auth("public-secret")):
        listing = await client.get("/v1/approvals", headers=headers)
        assert listing.status_code == 403
        approve = await _approve(client, approval_id, headers)
        assert approve.status_code == 403
        deny = await client.post(
            f"/v1/approvals/{approval_id}/deny",
            json={"reason": "not allowed"},
            headers=headers,
        )
        assert deny.status_code == 403

    denied = await audit_events(seeded.database, decision="denied")
    assert any(
        event.actor_id == seeded.trusted_id
        and event.action == "approval.decide.authorize"
        for event in denied
    )
    assert any(
        event.actor_id == seeded.public_id
        and event.action == "approval.list.authorize"
        for event in denied
    )


async def test_approval_authorizes_one_exact_action_then_is_consumed(
    client, seeded
) -> None:
    parameters = {"target": "vm", "command_hash": "hash-one"}
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters=parameters,
        headers=auth("owner-secret"),
    )
    assert requested.status_code == 201, requested.text
    approval_id = requested.json()["id"]
    assert requested.json()["status"] == "pending"

    pending = await client.get("/v1/approvals?status=pending", headers=auth("owner-secret"))
    assert pending.status_code == 200
    assert [item["id"] for item in pending.json()] == [approval_id]

    approved = await _approve(client, approval_id, auth("owner-secret"))
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert approved.json()["decided_by_person_id"] == seeded.owner_id

    mismatch = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm", "command_hash": "hash-two"},
        headers=auth("owner-secret"),
    )
    assert mismatch.status_code == 403
    assert "terminal.execute" not in mismatch.text

    allowed = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm", "command_hash": "hash-one"},
        headers=auth("owner-secret"),
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json() == {
        "authorized": True,
        "action": "terminal.execute",
        "resource": "terminal:vm",
    }

    reused = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm", "command_hash": "hash-one"},
        headers=auth("owner-secret"),
    )
    assert reused.status_code == 403

    async with seeded.database.Session() as session:
        stored = await session.scalar(
            select(Approval).where(Approval.id == approval_id)
        )
    assert stored is not None
    assert stored.consumed_at is not None

    for action in (
        "approval.request",
        "approval.approve",
        "approval.consume",
    ):
        events = await audit_events(seeded.database, action=action)
        assert len(events) == 1
        assert metadata(events[0])["action"] == "terminal.execute"
    assert len(await audit_events(seeded.database, action="terminal.execute", decision="allowed")) == 1
    assert len(await audit_events(seeded.database, action="terminal.execute", decision="denied")) == 2


async def test_denied_expired_and_wrong_parameters_do_not_authorize(
    client, seeded
) -> None:
    denied_request = await _request_approval(
        client,
        action="external_message.send",
        resource="message:discord:friend",
        parameters={"channel": "discord", "recipient": "friend"},
        headers=auth("owner-secret"),
    )
    assert denied_request.status_code == 201
    denied_id = denied_request.json()["id"]
    denied = await client.post(
        f"/v1/approvals/{denied_id}/deny",
        json={"reason": "too risky"},
        headers=auth("owner-secret"),
    )
    assert denied.status_code == 200
    assert denied.json()["status"] == "denied"
    blocked = await client.post(
        "/v1/actions/authorize",
        json={"kind": "external_message", "channel": "discord", "recipient": "friend"},
        headers=auth("owner-secret"),
    )
    assert blocked.status_code == 403

    expired_request = await _request_approval(
        client,
        action="external_message.send",
        resource="message:discord:friend",
        parameters={"channel": "discord", "recipient": "friend"},
        headers=auth("owner-secret"),
    )
    assert expired_request.status_code == 201
    expired_id = expired_request.json()["id"]
    assert (
        await _approve(client, expired_id, auth("owner-secret"))
    ).status_code == 200
    async with seeded.database.Session() as session:
        approval = await session.scalar(
            select(Approval).where(Approval.id == expired_id)
        )
        assert approval is not None
        approval.expires_at = utc_now() - timedelta(seconds=1)
        await session.commit()
    expired = await client.post(
        "/v1/actions/authorize",
        json={"kind": "external_message", "channel": "discord", "recipient": "friend"},
        headers=auth("owner-secret"),
    )
    assert expired.status_code == 403

    content_request = await _request_approval(
        client,
        action="external_message.send",
        resource="message:discord:friend",
        parameters={
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "hash-a",
        },
        headers=auth("owner-secret"),
    )
    assert content_request.status_code == 201
    assert (
        await _approve(client, content_request.json()["id"], auth("owner-secret"))
    ).status_code == 200
    wrong_content = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "external_message",
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "hash-b",
        },
        headers=auth("owner-secret"),
    )
    assert wrong_content.status_code == 403
    exact_content = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "external_message",
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "hash-a",
        },
        headers=auth("owner-secret"),
    )
    assert exact_content.status_code == 200, exact_content.text

    second_decision = await client.post(
        f"/v1/approvals/{denied_id}/approve",
        json={"reason": "changed mind"},
        headers=auth("owner-secret"),
    )
    assert second_decision.status_code == 400


async def test_approval_route_rejects_missing_fields_and_unknown_status(
    client, seeded
) -> None:
    missing_target = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal"},
        headers=auth("owner-secret"),
    )
    assert missing_target.status_code == 400
    missing_channel = await client.post(
        "/v1/actions/authorize",
        json={"kind": "external_message", "recipient": "friend"},
        headers=auth("owner-secret"),
    )
    assert missing_channel.status_code == 400
    bad_status = await client.get(
        "/v1/approvals?status=bogus", headers=auth("owner-secret")
    )
    assert bad_status.status_code == 400
    missing = await client.post(
        "/v1/approvals/missing/approve", headers=auth("owner-secret")
    )
    assert missing.status_code == 404


async def test_approval_storage_outage_fails_closed_through_production_route(
    client, seeded
) -> None:
    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE approvals")
    response = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm"},
        headers=auth("owner-secret"),
    )
    assert response.status_code == 503
    assert response.json() == {
        "detail": "Approval service is unavailable; the action was denied."
    }
    assert "Traceback" not in response.text
    denied = await audit_events(
        seeded.database, action="terminal.execute", decision="denied"
    )
    assert len(denied) == 1
    assert metadata(denied[0])["approval"] == "unavailable"
