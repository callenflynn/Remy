from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from src.api import approvals as approvals_service
from src.api.approvals import PersistentApprovalService
from src.api.audit import AuditUnavailable
from src.api.errors import InvalidRequest
from src.api.models import Approval, utc_now
from src.api.policy import ApprovalRequest
from tests.support import audit_events, auth, metadata, principal_for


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


async def _grant(client, seeded, capability: str, resource_scope: str) -> str:
    response = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": capability,
            "resource_scope": resource_scope,
            "reason": "approval test access",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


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
    await _grant(client, seeded, "terminal", "terminal:vm")
    requester = auth("friend-secret")
    parameters = {"target": "vm", "command_hash": "hash-one"}
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters=parameters,
        headers=requester,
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
        headers=requester,
    )
    assert mismatch.status_code == 403
    assert "terminal.execute" not in mismatch.text

    allowed = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm", "command_hash": "hash-one"},
        headers=requester,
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
        headers=requester,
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
    for action in ("approval.request", "approval.approve", "approval.consume"):
        events = await audit_events(seeded.database, action=action)
        assert "hash-one" not in (events[0].metadata_json or "")
        assert "hash-one" not in events[0].reason


async def test_denied_expired_and_wrong_parameters_do_not_authorize(
    client, seeded
) -> None:
    await _grant(client, seeded, "external_message", "message:discord:friend")
    requester = auth("friend-secret")
    denied_request = await _request_approval(
        client,
        action="external_message.send",
        resource="message:discord:friend",
        parameters={
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "denied-hash",
        },
        headers=requester,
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
    deny_events = await audit_events(seeded.database, action="approval.deny")
    assert len(deny_events) == 1
    assert metadata(deny_events[0])["status"] == "denied"
    blocked = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "external_message",
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "denied-hash",
        },
        headers=requester,
    )
    assert blocked.status_code == 403

    expired_request = await _request_approval(
        client,
        action="external_message.send",
        resource="message:discord:friend",
        parameters={
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "expired-hash",
        },
        headers=requester,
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
        json={
            "kind": "external_message",
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "expired-hash",
        },
        headers=requester,
    )
    assert expired.status_code == 403
    expired_again = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "external_message",
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "expired-hash",
        },
        headers=requester,
    )
    assert expired_again.status_code == 403
    expire_events = await audit_events(seeded.database, action="approval.expire")
    assert len(expire_events) == 1
    assert metadata(expire_events[0])["approval_id"] == expired_id
    async with seeded.database.Session() as session:
        stored_expired = await session.scalar(
            select(Approval).where(Approval.id == expired_id)
        )
    assert stored_expired is not None
    assert stored_expired.expired_at is not None
    assert stored_expired.consumed_at is None

    content_request = await _request_approval(
        client,
        action="external_message.send",
        resource="message:discord:friend",
        parameters={
            "channel": "discord",
            "recipient": "friend",
            "content_hash": "hash-a",
        },
        headers=requester,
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
        headers=requester,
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
        headers=requester,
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
    missing_command_hash = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm"},
        headers=auth("owner-secret"),
    )
    assert missing_command_hash.status_code == 400
    missing_channel = await client.post(
        "/v1/actions/authorize",
        json={"kind": "external_message", "recipient": "friend"},
        headers=auth("owner-secret"),
    )
    assert missing_channel.status_code == 400
    missing_content_hash = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "external_message",
            "channel": "discord",
            "recipient": "friend",
        },
        headers=auth("owner-secret"),
    )
    assert missing_content_hash.status_code == 400
    bad_status = await client.get(
        "/v1/approvals?status=bogus", headers=auth("owner-secret")
    )
    assert bad_status.status_code == 400
    missing = await client.post(
        "/v1/approvals/missing/approve", headers=auth("owner-secret")
    )
    assert missing.status_code == 404
    no_approval = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-without-approval",
        },
        headers=auth("owner-secret"),
    )
    assert no_approval.status_code == 403


async def test_approval_storage_outage_fails_closed_through_production_route(
    client, seeded
) -> None:
    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE approvals")
    response = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm", "command_hash": "hash-one"},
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


async def test_approval_binds_exact_action_resource_and_parameters(
    client, seeded
) -> None:
    await _grant(client, seeded, "terminal", "terminal:vm")
    requester = auth("friend-secret")
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-exact"},
        headers=requester,
    )
    assert requested.status_code == 201, requested.text
    approval_id = requested.json()["id"]
    assert (
        await _approve(client, approval_id, auth("owner-secret"))
    ).status_code == 200

    for body in (
        {"kind": "terminal", "target": "vm-two", "command_hash": "hash-exact"},
        {"kind": "terminal", "target": "VM", "command_hash": "hash-exact"},
        {"kind": "terminal", "target": "vm", "command_hash": "HASH-EXACT"},
        {"kind": "terminal", "target": "vm", "command_hash": "hash-other"},
    ):
        denied = await client.post(
            "/v1/actions/authorize", json=body, headers=requester
        )
        assert denied.status_code == 403, denied.text

    raw_body = (
        '{\n  "command_hash": "hash-exact", "kind": "terminal", '
        '"target": "vm"\n}'
    )
    allowed = await client.post(
        "/v1/actions/authorize",
        content=raw_body,
        headers={**requester, "Content-Type": "application/json"},
    )
    assert allowed.status_code == 200, allowed.text

    omitted_request = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm"},
        headers=requester,
    )
    assert omitted_request.status_code == 201
    omitted_id = omitted_request.json()["id"]
    assert (
        await _approve(client, omitted_id, auth("owner-secret"))
    ).status_code == 200
    omitted = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-exact",
        },
        headers=requester,
    )
    assert omitted.status_code == 403


async def test_approval_parameter_canonicalization_and_secret_rejection(seeded) -> None:
    owner = await principal_for(seeded.database, seeded.settings, "owner-secret")
    friend = await principal_for(seeded.database, seeded.settings, "friend-secret")
    async with seeded.database.Session() as session:
        with pytest.raises(InvalidRequest):
            await approvals_service.create_approval(
                session,
                friend,
                action="terminal.execute",
                resource="terminal:vm",
                parameters={"api_key": "sk-secret-value"},
                reason="bad secret",
                ttl_seconds=900,
            )
        approval = await approvals_service.create_approval(
            session,
            friend,
            action="custom.action",
            resource="resource:1",
            parameters={"b": 1, "a": 2},
            reason="canonical test",
            ttl_seconds=900,
        )
        await approvals_service.decide_approval(
            session, owner, approval_id=approval.id, approve=True, reason="ok"
        )
        service = PersistentApprovalService(session, friend.person_id)
        assert not await service.approve(
            ApprovalRequest(
                action="other.action",
                resource="resource:1",
                parameters={"a": 2, "b": 1},
            )
        )
        assert not await service.approve(
            ApprovalRequest(
                action="custom.action",
                resource="resource:1",
                parameters={"a": "2", "b": 1},
            )
        )
        assert not await service.approve(
            ApprovalRequest(
                action="custom.action",
                resource="resource:1",
                parameters={"a": 2.0, "b": 1},
            )
        )
        assert await service.approve(
            ApprovalRequest(
                action="custom.action",
                resource="resource:1",
                parameters={"a": 2, "b": 1},
            )
        )
        await session.commit()
        assert not await service.approve(
            ApprovalRequest(
                action="custom.action",
                resource="resource:1",
                parameters={"a": 2, "b": 1},
            )
        )


async def test_approval_rejects_secret_parameters_without_echoing_them(
    client, seeded
) -> None:
    for parameters in (
        {"access_token": "sk-secret-value"},
        {"target": "vm", "command_hash": "Bearer top-secret-token"},
        {"authorization": "Basic abcdef"},
    ):
        response = await _request_approval(
            client,
            action="terminal.execute",
            resource="terminal:vm",
            parameters=parameters,
            headers=auth("owner-secret"),
        )
        assert response.status_code == 400
        for leaked in (
            "sk-secret-value",
            "top-secret-token",
            "abcdef",
            "Bearer",
        ):
            assert leaked not in response.text
    async with seeded.database.Session() as session:
        approvals = (await session.execute(select(Approval))).scalars().all()
    assert approvals == []
    assert await audit_events(seeded.database, action="approval.request") == []


async def test_action_authorize_rejects_extra_fields(client, seeded) -> None:
    response = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-one",
            "rank": 0,
            "capability": "profile:admin",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 422
    approval = await client.post(
        "/v1/approvals",
        json={
            "action": "terminal.execute",
            "resource": "terminal:vm",
            "parameters": {"target": "vm"},
            "reason": "extra field",
            "requested_by_person_id": seeded.owner_id,
        },
        headers=auth("owner-secret"),
    )
    assert approval.status_code == 422


async def test_rank_one_with_capability_can_consume_once(client, seeded) -> None:
    await _grant(client, seeded, "terminal", "terminal:vm")
    friend_headers = auth("friend-secret")
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-friend"},
        headers=friend_headers,
    )
    assert requested.status_code == 201, requested.text
    approval_id = requested.json()["id"]
    assert (
        await _approve(client, approval_id, auth("owner-secret"))
    ).status_code == 200
    allowed = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-friend",
        },
        headers=friend_headers,
    )
    assert allowed.status_code == 200, allowed.text
    reused = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-friend",
        },
        headers=friend_headers,
    )
    assert reused.status_code == 403
    consume_events = await audit_events(seeded.database, action="approval.consume")
    assert len(consume_events) == 1
    assert consume_events[0].actor_id == seeded.trusted_id


async def test_rank_one_without_capability_and_public_cannot_consume(
    client, seeded
) -> None:
    for token in ("friend-secret", "public-secret"):
        headers = auth(token)
        requested = await _request_approval(
            client,
            action="terminal.execute",
            resource="terminal:vm",
            parameters={"target": "vm", "command_hash": f"hash-{token}"},
            headers=headers,
        )
        assert requested.status_code == 201, requested.text
        approval_id = requested.json()["id"]
        assert (
            await _approve(client, approval_id, auth("owner-secret"))
        ).status_code == 200
        denied = await client.post(
            "/v1/actions/authorize",
            json={
                "kind": "terminal",
                "target": "vm",
                "command_hash": f"hash-{token}",
            },
            headers=headers,
        )
        assert denied.status_code == 403, denied.text
        async with seeded.database.Session() as session:
            stored = await session.scalar(
                select(Approval).where(Approval.id == approval_id)
            )
        assert stored is not None
        assert stored.consumed_at is None


async def test_approval_invalid_after_requester_revocation_or_grant_revocation(
    client, seeded
) -> None:
    grant_id = await _grant(client, seeded, "terminal", "terminal:vm")
    friend_headers = auth("friend-secret")
    first = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-revoke-grant"},
        headers=friend_headers,
    )
    assert first.status_code == 201
    assert (
        await _approve(client, first.json()["id"], auth("owner-secret"))
    ).status_code == 200
    revoked_grant = await client.post(
        f"/v1/grants/{grant_id}/revoke",
        json={"reason": "approval test"},
        headers=auth("owner-secret"),
    )
    assert revoked_grant.status_code == 200
    denied_after_grant = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-revoke-grant",
        },
        headers=friend_headers,
    )
    assert denied_after_grant.status_code == 403
    async with seeded.database.Session() as session:
        stored = await session.scalar(
            select(Approval).where(Approval.id == first.json()["id"])
        )
    assert stored is not None
    assert stored.consumed_at is None

    await _grant(client, seeded, "terminal", "terminal:vm")
    second = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-revoke-person"},
        headers=friend_headers,
    )
    assert second.status_code == 201
    assert (
        await _approve(client, second.json()["id"], auth("owner-secret"))
    ).status_code == 200
    revoked_person = await client.post(
        f"/v1/people/{seeded.trusted_id}/revoke",
        json={"reason": "compromised"},
        headers=auth("owner-secret"),
    )
    assert revoked_person.status_code == 200
    denied_after_person = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-revoke-person",
        },
        headers=friend_headers,
    )
    assert denied_after_person.status_code == 403
    async with seeded.database.Session() as session:
        stored = await session.scalar(
            select(Approval).where(Approval.id == second.json()["id"])
        )
    assert stored is not None
    assert stored.consumed_at is None


async def test_approval_invalid_after_requester_demotion(client, seeded) -> None:
    await _grant(client, seeded, "terminal", "terminal:vm")
    friend_headers = auth("friend-secret")
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-demote"},
        headers=friend_headers,
    )
    assert requested.status_code == 201
    assert (
        await _approve(client, requested.json()["id"], auth("owner-secret"))
    ).status_code == 200
    demoted = await client.post(
        f"/v1/people/{seeded.trusted_id}/rank",
        json={"rank": 2, "reason": "demoted"},
        headers=auth("owner-secret"),
    )
    assert demoted.status_code == 200
    denied = await client.post(
        "/v1/actions/authorize",
        json={
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash-demote",
        },
        headers=friend_headers,
    )
    assert denied.status_code == 403
    async with seeded.database.Session() as session:
        stored = await session.scalar(
            select(Approval).where(Approval.id == requested.json()["id"])
        )
    assert stored is not None
    assert stored.consumed_at is None


async def test_expired_pending_approval_cannot_be_approved_and_is_audited_once(
    client, seeded
) -> None:
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-expired"},
        headers=auth("owner-secret"),
    )
    assert requested.status_code == 201
    approval_id = requested.json()["id"]
    async with seeded.database.Session() as session:
        approval = await session.scalar(
            select(Approval).where(Approval.id == approval_id)
        )
        assert approval is not None
        approval.expires_at = utc_now() - timedelta(seconds=1)
        await session.commit()
    first = await _approve(client, approval_id, auth("owner-secret"))
    assert first.status_code == 400
    second = await _approve(client, approval_id, auth("owner-secret"))
    assert second.status_code == 400
    events = await audit_events(seeded.database, action="approval.expire")
    assert len(events) == 1
    assert metadata(events[0])["approval_id"] == approval_id
    async with seeded.database.Session() as session:
        stored = await session.scalar(
            select(Approval).where(Approval.id == approval_id)
        )
    assert stored is not None
    assert stored.status == "pending"
    assert stored.expired_at is not None
    assert stored.consumed_at is None


async def test_concurrent_approval_consumption_allows_exactly_one(
    client, seeded
) -> None:
    await _grant(client, seeded, "terminal", "terminal:vm")
    requester = auth("friend-secret")
    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-race"},
        headers=requester,
    )
    assert requested.status_code == 201
    approval_id = requested.json()["id"]
    assert (
        await _approve(client, approval_id, auth("owner-secret"))
    ).status_code == 200
    body = {
        "kind": "terminal",
        "target": "vm",
        "command_hash": "hash-race",
    }
    first, second = await asyncio.gather(
        client.post(
            "/v1/actions/authorize", json=body, headers=requester
        ),
        client.post(
            "/v1/actions/authorize", json=body, headers=requester
        ),
    )
    statuses = sorted([first.status_code, second.status_code])
    assert statuses.count(200) == 1, statuses
    assert statuses[1] == 403, statuses
    consume_events = await audit_events(seeded.database, action="approval.consume")
    assert len(consume_events) == 1


async def test_approval_audit_failures_roll_back_mutations(
    client, seeded, monkeypatch
) -> None:
    await _grant(client, seeded, "terminal", "terminal:vm")
    requester = auth("friend-secret")

    async def fail_audit(*args, **kwargs):
        raise AuditUnavailable(
            "The audit service is unavailable; the action was not authorized."
        )

    with monkeypatch.context() as patch:
        patch.setattr(approvals_service, "add_audit_event", fail_audit)
        create_blocked = await _request_approval(
            client,
            action="terminal.execute",
            resource="terminal:vm",
            parameters={"target": "vm", "command_hash": "hash-audit-create"},
            headers=requester,
        )
        assert create_blocked.status_code == 503
    async with seeded.database.Session() as session:
        assert (await session.execute(select(Approval))).scalars().all() == []

    requested = await _request_approval(
        client,
        action="terminal.execute",
        resource="terminal:vm",
        parameters={"target": "vm", "command_hash": "hash-audit-decision"},
        headers=requester,
    )
    assert requested.status_code == 201
    approval_id = requested.json()["id"]
    with monkeypatch.context() as patch:
        patch.setattr(approvals_service, "add_audit_event", fail_audit)
        decision_blocked = await _approve(
            client, approval_id, auth("owner-secret")
        )
        assert decision_blocked.status_code == 503
    async with seeded.database.Session() as session:
        stored = await session.scalar(
            select(Approval).where(Approval.id == approval_id)
        )
    assert stored is not None
    assert stored.status == "pending"

    assert (
        await _approve(client, approval_id, auth("owner-secret"))
    ).status_code == 200
    body = {
        "kind": "terminal",
        "target": "vm",
        "command_hash": "hash-audit-decision",
    }
    with monkeypatch.context() as patch:
        patch.setattr(approvals_service, "add_audit_event", fail_audit)
        consume_blocked = await client.post(
            "/v1/actions/authorize", json=body, headers=requester
        )
        assert consume_blocked.status_code == 503
    async with seeded.database.Session() as session:
        stored = await session.scalar(
            select(Approval).where(Approval.id == approval_id)
        )
    assert stored is not None
    assert stored.consumed_at is None
    retried = await client.post(
        "/v1/actions/authorize", json=body, headers=requester
    )
    assert retried.status_code == 200, retried.text
