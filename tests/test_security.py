from __future__ import annotations

import json

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.main import app
from src.api.models import Person, utc_now
from src.api.security import (
    Capability,
    IdentityUnavailable,
    TrustRank,
    resolve_credential,
)
from tests.support import audit_events, auth, principal_for


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "remy_owner_token": "owner-secret",
        "remy_public_token": "public-secret",
        "remy_trusted_tokens_json": json.dumps(
            [{"token": "friend-secret", "subject_id": "friend"}]
        ),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_missing_owner_configuration_fails_closed() -> None:
    with pytest.raises(IdentityUnavailable):
        resolve_credential(
            "Bearer public-secret",
            Settings(_env_file=None, remy_public_token="public-secret"),
        )


def test_invalid_trusted_token_config_fails_closed() -> None:
    with pytest.raises(IdentityUnavailable):
        resolve_credential("Bearer friend-secret", settings(remy_trusted_tokens_json="not-json"))
    with pytest.raises(IdentityUnavailable):
        resolve_credential(
            "Bearer friend-secret",
            settings(
                remy_trusted_tokens_json=json.dumps(
                    [
                        {
                            "token": "friend-secret",
                            "subject_id": "friend",
                            "capabilities": ["calendar"],
                        }
                    ]
                )
            ),
        )


def test_duplicate_credentials_fail_closed() -> None:
    with pytest.raises(IdentityUnavailable):
        resolve_credential(
            "Bearer owner-secret",
            settings(remy_public_token="owner-secret"),
        )
    with pytest.raises(IdentityUnavailable):
        resolve_credential(
            "Bearer owner-secret",
            settings(
                remy_trusted_tokens_json=json.dumps(
                    [{"token": "owner-secret", "subject_id": "friend"}]
                )
            ),
        )


def test_bearer_parsing_rejects_missing_malformed_and_unknown_tokens() -> None:
    with pytest.raises(HTTPException) as missing:
        resolve_credential(None, settings())
    assert missing.value.status_code == 401
    with pytest.raises(HTTPException) as malformed:
        resolve_credential("Token owner-secret", settings())
    assert malformed.value.status_code == 401
    with pytest.raises(HTTPException) as unknown:
        resolve_credential("Bearer claimed-user", settings())
    assert unknown.value.status_code == 401


def test_credentials_map_to_subject_only() -> None:
    owner = resolve_credential("Bearer owner-secret", settings())
    assert owner.subject_id == "owner"
    assert owner.rank_cap is TrustRank.OWNER
    trusted = resolve_credential("Bearer friend-secret", settings())
    assert trusted.subject_id == "friend"
    assert trusted.rank_cap is TrustRank.TRUSTED
    public = resolve_credential("Bearer public-secret", settings())
    assert public.subject_id == "public"
    assert public.rank_cap is TrustRank.PUBLIC


async def test_token_configuration_cannot_elevate_stored_rank(client, seeded) -> None:
    trusted_config = seeded.settings.model_copy(
        update={
            "remy_trusted_tokens_json": json.dumps(
                [{"token": "trusted-owner-token", "subject_id": "owner"}]
            )
        }
    )
    app.dependency_overrides[get_settings] = lambda: trusted_config
    trusted_owner = await principal_for(
        seeded.database, trusted_config, "trusted-owner-token"
    )
    assert trusted_owner.rank is TrustRank.TRUSTED
    assert trusted_owner.can(Capability.CHAT)
    assert not trusted_owner.can(Capability.PROFILE_ADMIN)
    response = await client.get(
        "/v1/profiles", headers=auth("trusted-owner-token")
    )
    assert response.status_code == 403

    public_config = seeded.settings.model_copy(
        update={"remy_public_subject_id": "friend"}
    )
    app.dependency_overrides[get_settings] = lambda: public_config
    public_friend = await principal_for(seeded.database, public_config, "public-secret")
    assert public_friend.rank is TrustRank.PUBLIC
    assert public_friend.capabilities == frozenset({Capability.CHAT})
    response = await client.get(
        "/v1/memory/conversations", headers=auth("public-secret")
    )
    assert response.status_code == 403

    wrong_owner_config = seeded.settings.model_copy(
        update={"remy_owner_subject_id": "friend"}
    )
    app.dependency_overrides[get_settings] = lambda: wrong_owner_config
    response = await client.get("/v1/profiles", headers=auth("owner-secret"))
    assert response.status_code == 403


async def test_owner_principal_has_owner_rank_and_all_capabilities(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "owner-secret")
    assert principal.subject_id == "owner"
    assert principal.rank is TrustRank.OWNER
    assert principal.can(Capability.TERMINAL)
    assert principal.can(Capability.PROFILE_ADMIN)


async def test_rank_one_principal_only_has_chat_without_grants(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "friend-secret")
    assert principal.rank is TrustRank.TRUSTED
    assert principal.capabilities == frozenset({Capability.CHAT})


async def test_rank_two_principal_is_public_chat_only(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "public-secret")
    assert principal.rank is TrustRank.PUBLIC
    assert principal.capabilities == frozenset({Capability.CHAT})


async def test_missing_bearer_malformed_and_unknown_tokens_return_401(client) -> None:
    payload = {"messages": [{"role": "user", "content": "hello"}]}
    assert (await client.post("/v1/chat/stream", json=payload)).status_code == 401
    assert (
        await client.post(
            "/v1/chat/stream", json=payload, headers={"Authorization": "Token owner-secret"}
        )
    ).status_code == 401
    assert (
        await client.post(
            "/v1/chat/stream", json=payload, headers=auth("unknown-secret")
        )
    ).status_code == 401


async def test_claimed_identity_headers_never_authenticate(client, seeded) -> None:
    payload = {"messages": [{"role": "user", "content": "hello"}]}
    response = await client.post(
        "/v1/chat/stream",
        json=payload,
        headers={"X-Remy-User": "owner", "X-User-Id": seeded.owner_id},
    )
    assert response.status_code == 401

    response = await client.get(
        "/v1/memory/conversations",
        headers={**auth("public-secret"), "X-Remy-User": "owner"},
    )
    assert response.status_code == 403


async def test_owner_trusted_and_public_chat_stream_honest_provider_failure(
    client,
) -> None:
    payload = {"messages": [{"role": "user", "content": "hello"}]}
    for token in ("owner-secret", "friend-secret", "public-secret"):
        response = await client.post(
            "/v1/chat/stream", json=payload, headers=auth(token)
        )
        assert response.status_code == 200
        assert "event: ready" in response.text
        assert "provider_not_configured" in response.text
        assert "event: token" not in response.text
        assert "event: done" not in response.text


async def test_missing_owner_configuration_returns_503(client, seeded) -> None:
    broken = seeded.settings.model_copy(update={"remy_owner_token": None})
    app.dependency_overrides[get_settings] = lambda: broken
    response = await client.post(
        "/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth("owner-secret"),
    )
    assert response.status_code == 503


async def test_invalid_trusted_token_configuration_returns_503(client, seeded) -> None:
    broken = seeded.settings.model_copy(update={"remy_trusted_tokens_json": "[{"})
    app.dependency_overrides[get_settings] = lambda: broken
    response = await client.post(
        "/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth("owner-secret"),
    )
    assert response.status_code == 503


async def test_revoked_identity_is_denied_and_audited(client, seeded) -> None:
    async with seeded.database.Session() as session:
        person = await session.get(Person, seeded.trusted_id)
        assert person is not None
        person.is_active = False
        person.revoked_at = utc_now()
        await session.commit()

    response = await client.post(
        "/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth("friend-secret"),
    )
    assert response.status_code == 403
    events = await audit_events(seeded.database, action="authenticate", decision="denied")
    assert any(event.actor_id == "friend" for event in events)


async def test_denied_memory_request_is_audited(client, seeded) -> None:
    response = await client.get(
        "/v1/memory/conversations", headers=auth("public-secret")
    )
    assert response.status_code == 403
    events = await audit_events(seeded.database, actor_id=seeded.public_id, decision="denied")
    assert any(event.action == "memory.list" for event in events)


async def test_database_outage_fails_closed(client, seeded) -> None:
    broken_engine = create_async_engine("sqlite+aiosqlite:////nonexistent-remy-dir/remy.db")
    broken_factory = async_sessionmaker(broken_engine, expire_on_commit=False)

    async def override_get_session():
        async with broken_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    response = await client.post(
        "/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth("owner-secret"),
    )
    await broken_engine.dispose()
    assert response.status_code == 503


async def test_audit_outage_fails_closed_before_chat(client, seeded) -> None:
    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE audit_events")
    response = await client.post(
        "/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth("owner-secret"),
    )
    assert response.status_code == 503
    assert "event: ready" not in response.text


async def test_unknown_token_is_audited_without_recording_the_token(client, seeded) -> None:
    response = await client.post(
        "/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth("unknown-secret-value"),
    )
    assert response.status_code == 401
    events = await audit_events(seeded.database, action="authenticate", decision="denied")
    assert len(events) == 1
    assert events[0].actor_id == "anonymous"
    assert "not recognized" in events[0].reason
    assert "unknown-secret-value" not in events[0].reason
    assert "unknown-secret-value" not in events[0].metadata_json


async def test_audit_outage_on_denied_request_fails_closed(client, seeded) -> None:
    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE audit_events")
    response = await client.get(
        "/v1/memory/conversations", headers=auth("public-secret")
    )
    assert response.status_code == 503
