from __future__ import annotations

import json

from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.api.db import get_session
from src.api.main import (
    app,
    identity_rejected_handler,
    identity_unavailable_handler,
    unhandled_exception_handler,
)
from src.api.policy import authorize_terminal_use
from src.api.security import (
    IdentityRejected,
    IdentityUnavailable,
    Principal,
    authenticated_principal,
)
from tests.support import audit_events, auth, metadata


async def test_memory_not_found_returns_safe_404(client, seeded) -> None:
    response = await client.get(
        "/v1/memory/conversations/missing-conversation/messages",
        headers=auth("owner-secret"),
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Conversation not found."}
    assert "SELECT" not in response.text
    assert "Traceback" not in response.text


async def test_resource_not_found_returns_safe_404(client, seeded) -> None:
    missing_profile = await client.patch(
        "/v1/profiles/missing-profile",
        json={"name": "Updated"},
        headers=auth("owner-secret"),
    )
    assert missing_profile.status_code == 404

    missing_grant = await client.post(
        "/v1/grants/missing-grant/revoke",
        json={"reason": "cleanup"},
        headers=auth("owner-secret"),
    )
    assert missing_grant.status_code == 404

    missing_owner = await client.post(
        "/v1/profiles",
        json={"name": "Orphan", "owner_person_id": "missing-person"},
        headers=auth("owner-secret"),
    )
    assert missing_owner.status_code == 404

    for response in (missing_profile, missing_grant, missing_owner):
        assert "SELECT" not in response.text
        assert "Traceback" not in response.text


async def test_invalid_request_returns_safe_400(client, seeded) -> None:
    owner_only = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": "profile:admin",
            "resource_scope": "profiles",
            "reason": "attempt escalation",
        },
        headers=auth("owner-secret"),
    )
    assert owner_only.status_code == 400

    profile = await client.post(
        "/v1/profiles",
        json={"name": "Assistant"},
        headers=auth("owner-secret"),
    )
    assert profile.status_code == 201
    empty_update = await client.patch(
        f"/v1/profiles/{profile.json()['id']}",
        json={},
        headers=auth("owner-secret"),
    )
    assert empty_update.status_code == 400

    for response in (owner_only, empty_update):
        assert "Traceback" not in response.text


async def test_database_outage_returns_generic_503_without_paths_or_sql(
    client, seeded
) -> None:
    secret_path = "remy-private-outage-path"
    broken_engine = create_async_engine(
        f"sqlite+aiosqlite:////tmp/{secret_path}/remy.db"
    )
    broken_factory = async_sessionmaker(broken_engine, expire_on_commit=False)

    async def override_get_session():
        async with broken_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    response = await client.get(
        "/v1/memory/conversations", headers=auth("owner-secret")
    )
    admin_response = await client.get(
        "/v1/profiles", headers=auth("owner-secret")
    )
    await broken_engine.dispose()

    for item in (response, admin_response):
        assert item.status_code == 503
        assert item.json() == {
            "detail": "Identity storage is unavailable; the action was denied."
        }
        for leaked in (
            secret_path,
            "/tmp/",
            "sqlite",
            "SELECT",
            "Traceback",
            "owner-secret",
        ):
            assert leaked not in item.text


async def test_unknown_token_error_never_echoes_token_or_traceback(client) -> None:
    response = await client.get(
        "/v1/memory/conversations", headers=auth("unknown-secret-value")
    )
    assert response.status_code == 401
    for leaked in ("unknown-secret-value", "Traceback", "SELECT"):
        assert leaked not in response.text


async def test_identity_and_unexpected_error_handlers_return_safe_json() -> None:
    rejected = await identity_rejected_handler(
        None,
        IdentityRejected(
            "not_owner", "This identity is not valid for the configured owner."
        ),
    )
    assert rejected.status_code == 403
    assert json.loads(rejected.body) == {
        "detail": "This identity is not valid for the configured owner."
    }

    unavailable = await identity_unavailable_handler(
        None, IdentityUnavailable("Identity service is unavailable.")
    )
    assert unavailable.status_code == 503
    assert json.loads(unavailable.body) == {
        "detail": "Identity service is unavailable."
    }

    unhandled = await unhandled_exception_handler(
        None, RuntimeError("password=super-secret sqlite:///tmp/private.db")
    )
    assert unhandled.status_code == 500
    body = unhandled.body.decode()
    assert json.loads(body) == {"detail": "An internal error occurred."}
    for leaked in ("super-secret", "sqlite", "RuntimeError", "Traceback"):
        assert leaked not in body


async def test_approval_outage_returns_safe_503_through_api(client, seeded) -> None:
    path = "/__test_approval_outage__"

    class BrokenApproval:
        async def approve(self, request) -> bool:
            raise RuntimeError("approval backend password=super-secret")

    async def approval_route(
        principal: Principal = Depends(authenticated_principal),  # noqa: B008
        session=Depends(get_session),  # noqa: B008
    ) -> dict[str, bool]:
        await authorize_terminal_use(
            session,
            principal,
            "vm",
            approval=BrokenApproval(),
            command_hash="hash-one",
        )
        return {"approved": True}

    app.add_api_route(path, approval_route, methods=["POST"])
    try:
        response = await client.post(path, headers=auth("owner-secret"))
        assert response.status_code == 503
        assert response.json() == {
            "detail": "Approval service is unavailable; the action was denied."
        }
        assert "super-secret" not in response.text
        denied = await audit_events(
            seeded.database, action="terminal.execute", decision="denied"
        )
        assert len(denied) == 1
        assert "super-secret" not in (denied[0].metadata_json or "")
        assert metadata(denied[0])["approval"] == "unavailable"
    finally:
        app.router.routes = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) != path
        ]


async def test_unexpected_route_exception_returns_redacted_500(client, seeded) -> None:
    path = "/__test_unexpected_error__"

    async def boom() -> None:
        raise RuntimeError("password=super-secret /tmp/private.db SELECT * FROM secrets")

    app.add_api_route(path, boom, methods=["GET"])
    try:
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as raw_client:
            response = await raw_client.get(path)
        assert response.status_code == 500
        assert response.json() == {"detail": "An internal error occurred."}
        for leaked in (
            "super-secret",
            "/tmp/private.db",
            "SELECT",
            "RuntimeError",
            "Traceback",
        ):
            assert leaked not in response.text
    finally:
        app.router.routes = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) != path
        ]
