from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from src.api import auth as auth_service
from src.api.config import Settings
from src.api.errors import InvalidRequest
from src.api.models import Person, PersonCredential, PersonSession, utc_now
from tests.support import audit_events, auth

STRONG_PASSWORD = "correct-horse-battery-staple"


async def _set_credential(seeded, person_id: str, username: str, password: str) -> None:
    async with seeded.database.Session() as session:
        person = await session.get(Person, person_id)
        assert person is not None
        await auth_service.set_credential(
            session, person, username=username, password=password
        )
        await session.commit()


async def test_owner_password_login_session_cookie_and_logout(client, seeded) -> None:
    await _set_credential(seeded, seeded.owner_id, "Owner", STRONG_PASSWORD)

    bad = await client.post(
        "/v1/auth/login", json={"username": "owner", "password": "wrong-password-123"}
    )
    assert bad.status_code == 401
    assert bad.json()["detail"] == "Invalid username or password."
    denied = await audit_events(seeded.database, action="authenticate", decision="denied")
    assert len(denied) == 1
    assert "wrong-password-123" not in denied[0].reason
    assert "wrong-password-123" not in denied[0].metadata_json

    login = await client.post(
        "/v1/auth/login", json={"username": "owner", "password": STRONG_PASSWORD}
    )
    assert login.status_code == 200, login.text
    set_cookie = login.headers.get("set-cookie", "")
    assert "remy_session=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie
    body = login.json()
    assert body["person"]["subject_id"] == "owner"
    assert body["person"]["is_owner"] is True
    assert "chat" in body["person"]["capabilities"]
    assert "providers" in body and "connectors" in body["providers"]
    cookie_value = client.cookies.get("remy_session")
    assert cookie_value

    async with seeded.database.Session() as session:
        rows = (await session.execute(select(PersonSession))).scalars().all()
        assert len(rows) == 1
        assert rows[0].token_hash != cookie_value
        assert len(rows[0].token_hash) == 64
        credentials = (await session.execute(select(PersonCredential))).scalars().all()
        assert len(credentials) == 1
        assert credentials[0].password_hash.startswith("scrypt$")
        assert STRONG_PASSWORD not in credentials[0].password_hash

    me = await client.get("/v1/me")
    assert me.status_code == 200, me.text
    assert me.json()["person"]["subject_id"] == "owner"

    chat = await client.post(
        "/v1/chat/stream", json={"messages": [{"role": "user", "content": "hello"}]}
    )
    assert chat.status_code == 200
    assert "provider_not_configured" in chat.text

    logout = await client.post("/v1/auth/logout")
    assert logout.status_code == 204
    assert client.cookies.get("remy_session") is None
    assert (await client.get("/v1/me")).status_code == 401

    replay = await client.get("/v1/me", cookies={"remy_session": cookie_value})
    assert replay.status_code == 401


async def test_per_person_login_preserves_rank_and_denies_admin(client, seeded) -> None:
    await _set_credential(seeded, seeded.trusted_id, "friend", STRONG_PASSWORD)
    await _set_credential(seeded, seeded.public_id, "public-user", STRONG_PASSWORD)

    friend_login = await client.post(
        "/v1/auth/login", json={"username": "friend", "password": STRONG_PASSWORD}
    )
    assert friend_login.status_code == 200
    person = friend_login.json()["person"]
    assert person["subject_id"] == "friend"
    assert person["trust_rank"] == 1
    assert person["is_owner"] is False
    assert person["capabilities"] == ["chat"]
    assert (await client.get("/v1/profiles")).status_code == 403
    assert (await client.get("/v1/memory/conversations")).status_code == 403

    await client.post("/v1/auth/logout")
    public_login = await client.post(
        "/v1/auth/login", json={"username": "public-user", "password": STRONG_PASSWORD}
    )
    assert public_login.status_code == 200
    public = public_login.json()["person"]
    assert public["subject_id"] == "public"
    assert public["trust_rank"] == 2
    assert public["capabilities"] == ["chat"]


async def test_owner_provisions_credentials_and_password_change_revokes_sessions(
    client, seeded
) -> None:
    provision = await client.put(
        f"/v1/people/{seeded.trusted_id}/credentials",
        json={"username": "friend", "password": STRONG_PASSWORD},
        headers=auth("owner-secret"),
    )
    assert provision.status_code == 200, provision.text
    assert provision.json()["username"] == "friend"
    assert STRONG_PASSWORD not in provision.text

    non_owner = await client.put(
        f"/v1/people/{seeded.public_id}/credentials",
        json={"username": "public-user", "password": STRONG_PASSWORD},
        headers=auth("friend-secret"),
    )
    assert non_owner.status_code == 403

    weak = await client.put(
        f"/v1/people/{seeded.public_id}/credentials",
        json={"username": "public-user", "password": "short"},
        headers=auth("owner-secret"),
    )
    assert weak.status_code == 400

    duplicate = await client.put(
        f"/v1/people/{seeded.public_id}/credentials",
        json={"username": "friend", "password": STRONG_PASSWORD},
        headers=auth("owner-secret"),
    )
    assert duplicate.status_code == 400

    login = await client.post(
        "/v1/auth/login", json={"username": "friend", "password": STRONG_PASSWORD}
    )
    assert login.status_code == 200
    first_cookie = client.cookies.get("remy_session")
    async with seeded.database.Session() as session:
        person = await session.get(Person, seeded.trusted_id)
        assert person is not None
        await auth_service.set_credential(
            session, person, username="friend", password="another-strong-password"
        )
        await session.commit()

    old_session = await client.get("/v1/me", cookies={"remy_session": first_cookie})
    assert old_session.status_code == 401
    new_login = await client.post(
        "/v1/auth/login",
        json={"username": "friend", "password": "another-strong-password"},
    )
    assert new_login.status_code == 200


async def test_revoked_person_and_expired_session_cannot_authenticate(client, seeded) -> None:
    await _set_credential(seeded, seeded.trusted_id, "friend", STRONG_PASSWORD)
    login = await client.post(
        "/v1/auth/login", json={"username": "friend", "password": STRONG_PASSWORD}
    )
    assert login.status_code == 200
    token = client.cookies.get("remy_session")

    async with seeded.database.Session() as session:
        await session.execute(
            update(PersonSession)
            .where(PersonSession.person_id == seeded.trusted_id)
            .values(expires_at=utc_now() - timedelta(seconds=1))
        )
        await session.commit()
    assert (await client.get("/v1/me", cookies={"remy_session": token})).status_code == 401

    fresh_login = await client.post(
        "/v1/auth/login", json={"username": "friend", "password": STRONG_PASSWORD}
    )
    assert fresh_login.status_code == 200
    async with seeded.database.Session() as session:
        person = await session.get(Person, seeded.trusted_id)
        assert person is not None
        person.is_active = False
        person.revoked_at = utc_now()
        await session.commit()
    assert (await client.post("/v1/auth/logout")).status_code == 204
    relogin = await client.post(
        "/v1/auth/login", json={"username": "friend", "password": STRONG_PASSWORD}
    )
    assert relogin.status_code == 401


async def test_bootstrap_owner_credential_from_settings_does_not_overwrite(seeded) -> None:
    settings = Settings(
        _env_file=None,
        remy_owner_username="Boss",
        remy_owner_password=STRONG_PASSWORD,
    )
    async with seeded.database.Session() as session:
        created = await auth_service.bootstrap_owner_credential(session, settings)
        assert created is not None
        assert created.username == "boss"
    async with seeded.database.Session() as session:
        again = await auth_service.bootstrap_owner_credential(session, settings)
        assert again is None
        assert await auth_service.authenticate(session, "boss", STRONG_PASSWORD) is not None


@pytest.mark.parametrize(
    "username,password",
    [("x", STRONG_PASSWORD), ("bad user", STRONG_PASSWORD), ("owner", "too-short")],
)
async def test_credential_validation_rejects_invalid_input(seeded, username, password) -> None:
    async with seeded.database.Session() as session:
        person = await session.get(Person, seeded.trusted_id)
        assert person is not None
        with pytest.raises(InvalidRequest):
            await auth_service.set_credential(
                session, person, username=username, password=password
            )
        await session.rollback()
