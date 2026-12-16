from __future__ import annotations

from tests.support import auth


async def _grant(client, seeded, capability: str, scope: str) -> None:
    response = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": capability,
            "resource_scope": scope,
            "reason": "action registry test",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text


async def _approved_request(
    client,
    requester_headers: dict[str, str],
    *,
    action: str,
    resource: str,
    parameters: dict,
) -> str:
    requested = await client.post(
        "/v1/approvals",
        json={
            "action": action,
            "resource": resource,
            "parameters": parameters,
            "reason": "exact action test",
        },
        headers=requester_headers,
    )
    assert requested.status_code == 201, requested.text
    approval_id = requested.json()["id"]
    approved = await client.post(
        f"/v1/approvals/{approval_id}/approve",
        json={"reason": "reviewed"},
        headers=auth("owner-secret"),
    )
    assert approved.status_code == 200, approved.text
    return approval_id


async def test_registered_file_and_public_actions_require_exact_approval(
    client, seeded
) -> None:
    friend = auth("friend-secret")
    await _grant(client, seeded, "files", "file:/workspace/report.txt")
    await _grant(client, seeded, "files", "file:/workspace/old.txt")
    await _grant(client, seeded, "external_message", "public:blog")

    await _approved_request(
        client,
        friend,
        action="file.write",
        resource="file:/workspace/report.txt",
        parameters={"path": "/workspace/report.txt", "content_hash": "content-hash"},
    )
    mismatch = await client.post(
        "/v1/actions/authorize",
        json={
            "action": "file.write",
            "path": "/workspace/other.txt",
            "content_hash": "content-hash",
        },
        headers=friend,
    )
    assert mismatch.status_code == 403

    allowed = await client.post(
        "/v1/actions/authorize",
        json={
            "action": "file.write",
            "path": "/workspace/report.txt",
            "content_hash": "content-hash",
        },
        headers=friend,
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json() == {
        "authorized": True,
        "action": "file.write",
        "resource": "file:/workspace/report.txt",
    }
    replay = await client.post(
        "/v1/actions/authorize",
        json={
            "action": "file.write",
            "path": "/workspace/report.txt",
            "content_hash": "content-hash",
        },
        headers=friend,
    )
    assert replay.status_code == 403

    await _approved_request(
        client,
        friend,
        action="file.delete",
        resource="file:/workspace/old.txt",
        parameters={"path": "/workspace/old.txt"},
    )
    extra_parameter = await client.post(
        "/v1/actions/authorize",
        json={
            "action": "file.delete",
            "path": "/workspace/old.txt",
            "content_hash": "not-allowed",
        },
        headers=friend,
    )
    assert extra_parameter.status_code == 400
    deleted = await client.post(
        "/v1/actions/authorize",
        json={"action": "file.delete", "path": "/workspace/old.txt"},
        headers=friend,
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["resource"] == "file:/workspace/old.txt"

    await _approved_request(
        client,
        friend,
        action="public.publish",
        resource="public:blog",
        parameters={"channel": "blog", "content_hash": "publish-hash"},
    )
    published = await client.post(
        "/v1/actions/authorize",
        json={
            "action": "public.publish",
            "channel": "blog",
            "content_hash": "publish-hash",
        },
        headers=friend,
    )
    assert published.status_code == 200, published.text
    assert published.json() == {
        "authorized": True,
        "action": "public.publish",
        "resource": "public:blog",
    }


async def test_arbitrary_action_or_capability_fields_are_rejected(client, seeded) -> None:
    friend = auth("friend-secret")
    arbitrary = await client.post(
        "/v1/actions/authorize",
        json={"action": "profile.admin", "target": "vm"},
        headers=friend,
    )
    assert arbitrary.status_code == 422

    both = await client.post(
        "/v1/actions/authorize",
        json={
            "action": "terminal.execute",
            "kind": "terminal",
            "target": "vm",
            "command_hash": "hash",
        },
        headers=friend,
    )
    assert both.status_code == 400

    neither = await client.post(
        "/v1/actions/authorize",
        json={"target": "vm", "command_hash": "hash"},
        headers=friend,
    )
    assert neither.status_code == 400

    capability_field = await client.post(
        "/v1/actions/authorize",
        json={
            "action": "terminal.execute",
            "target": "vm",
            "command_hash": "hash",
            "capability": "profile:admin",
        },
        headers=friend,
    )
    assert capability_field.status_code == 422


async def test_action_catalog_is_known_and_safe(client) -> None:
    response = await client.get("/v1/actions", headers=auth("public-secret"))
    assert response.status_code == 200
    catalog = {item["action"]: item for item in response.json()}
    assert set(catalog) == {
        "terminal.execute",
        "external_message.send",
        "file.write",
        "file.delete",
        "public.publish",
    }
    for item in catalog.values():
        assert item["approval_required"] is True
        assert item["side_effects"]
        assert "token" not in item["side_effects"].lower()
    assert catalog["terminal.execute"]["capability"] == "terminal"
    assert catalog["file.delete"]["required_parameters"] == ["path"]


async def test_owner_self_approval_cannot_unlock_a_gated_action(client) -> None:
    owner = auth("owner-secret")
    requested = await client.post(
        "/v1/approvals",
        json={
            "action": "terminal.execute",
            "resource": "terminal:vm",
            "parameters": {"target": "vm", "command_hash": "hash-owner"},
            "reason": "owner action",
        },
        headers=owner,
    )
    assert requested.status_code == 201
    approval_id = requested.json()["id"]
    self_approve = await client.post(
        f"/v1/approvals/{approval_id}/approve",
        json={"reason": "self"},
        headers=owner,
    )
    assert self_approve.status_code == 403
    blocked = await client.post(
        "/v1/actions/authorize",
        json={"kind": "terminal", "target": "vm", "command_hash": "hash-owner"},
        headers=owner,
    )
    assert blocked.status_code == 403
