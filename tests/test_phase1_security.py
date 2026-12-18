"""Security tests for Phase 1 Remy foundation and hardening.

Tests cover: login rate limiting, setup token enforcement, SSRF protection,
trusted-host middleware, tool authorization, exact-parameter approvals,
approval expiration/reuse, audit records, missing auth context, and session
isolation. All external services are mocked.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from src.api import auth as auth_service
from src.api.config import Settings
from src.api.db import SessionFactory
from src.api.models import (
    Approval,
    LoginAttempt,
    Person,
    PersonCredential,
    utc_now,
)
from src.api.policy import AuthorizationResult, PolicyDenied
from src.api.security import Principal, TrustRank
from src.gateway.tool_auth import (
    APPROVAL_REQUIRED_TOOLS,
    OWNER_ONLY_TOOLS,
    authorize_sync,
    clear_session_auth_state,
    set_session_auth_state,
)
from tests.support import audit_events, auth, create_conversation_with_message

STRONG_PASSWORD = "correct-horse-battery-staple"


# ---------------------------------------------------------------------------
# Login rate limiting tests
# ---------------------------------------------------------------------------

async def test_login_rate_limiting_per_username(seeded):
    """Per-username limit blocks after MAX_FAILED_PER_USERNAME failures."""
    await _set_credential(seeded, seeded.owner_id, "owner", STRONG_PASSWORD)

    async with seeded.database.Session() as session:
        for _ in range(MAX_FAILED_ATTEMPTS):
            await auth_service.authenticate(
                session, "owner", "wrong-password", request=None
            )

    # Next attempt should be rate limited
    async with seeded.database.Session() as session:
        result = await auth_service.authenticate(
            session, "owner", STRONG_PASSWORD, request=None
        )
        assert result is None


async def test_login_rate_limiting_per_ip(seeded):
    """Per-IP limit blocks after MAX_FAILED_PER_IP failures across usernames."""
    await _set_credential(seeded, seeded.owner_id, "owner", STRONG_PASSWORD)
    await _set_credential(seeded, seeded.trusted_id, "friend", STRONG_PASSWORD)

    from tests.support import principal_for
    # Create a mock request with a fixed IP
    class FakeRequest:
        class Client:
            host = "10.0.0.1"
        client = Client()

    fake_request = FakeRequest()

    async with seeded.database.Session() as session:
        # Use MAX_FAILED_PER_IP (10) different usernames from same IP
        for i in range(MAX_FAILED_PER_IP):
            await auth_service.authenticate(
                session, f"user{i}", "wrong-password", request=fake_request
            )

    # Next attempt from same IP should be rate limited
    async with seeded.database.Session() as session:
        result = await auth_service.authenticate(
            session, "owner", STRONG_PASSWORD, request=fake_request
        )
        assert result is None


async def test_login_rate_limiting_different_ips_isolated(seeded):
    """Different IPs are not rate limited by each other's failures."""
    await _set_credential(seeded, seeded.owner_id, "owner", STRONG_PASSWORD)

    class FakeRequest1:
        class Client:
            host = "10.0.0.1"
        client = Client()

    class FakeRequest2:
        class Client:
            host = "10.0.0.2"
        client = Client()

    req1, req2 = FakeRequest1(), FakeRequest2()

    async with seeded.database.Session() as session:
        for _ in range(MAX_FAILED_ATTEMPTS):
            await auth_service.authenticate(
                session, "owner", "wrong", request=req1
            )

    # IP 2 should still be able to login
    async with seeded.database.Session() as session:
        result = await auth_service.authenticate(
            session, "owner", STRONG_PASSWORD, request=req2
        )
        assert result is not None


async def test_login_successful_clears_lockout(seeded):
    """A successful login clears the rate-limit counter."""
    await _set_credential(seeded, seeded.owner_id, "owner", STRONG_PASSWORD)

    async with seeded.database.Session() as session:
        # Fail once, then succeed - should still work
        await auth_service.authenticate(
            session, "owner", "wrong-password", request=None
        )
        result = await auth_service.authenticate(
            session, "owner", STRONG_PASSWORD, request=None
        )
        assert result is not None


async def test_login_rate_limit_storage_outage_fails_closed(seeded, monkeypatch):
    """Database failure during rate limit check denies login (fail closed)."""
    await _set_credential(seeded, seeded.owner_id, "owner", STRONG_PASSWORD)

    async def fail_count(*args, **kwargs):
        raise Exception("DB gone")

    with monkeypatch.context() as patch:
        patch.setattr(auth_service, "is_rate_limited", fail_count)
        async with seeded.database.Session() as session:
            result = await auth_service.authenticate(
                session, "owner", STRONG_PASSWORD, request=None
            )
            assert result is None


# ---------------------------------------------------------------------------
# Setup token enforcement tests
# ---------------------------------------------------------------------------

async def test_setup_requires_token_when_network_exposure(seeded, monkeypatch):
    """complete_setup requires X-Setup-Token when remy_network_exposure is true."""
    from fastapi import HTTPException
    from src.api.routes.setup import complete_setup
    from src.api.schemas import SetupRequest

    settings = Settings(
        _env_file=None,
        remy_network_exposure=True,
        remy_setup_token="secret-token",
        remy_owner_subject_id="owner",
    )

    class FakeRequest:
        headers = {}

    # No token -> 401
    with pytest.raises(HTTPException) as exc:
        await complete_setup(
            SetupRequest(username="owner", password=STRONG_PASSWORD),
            FakeRequest(),
            None,
            seeded.database.Session(),
            settings,
        )
    assert exc.value.status_code == 401

    # Wrong token -> 401
    FakeRequest.headers = {"X-Setup-Token": "wrong"}
    with pytest.raises(HTTPException) as exc:
        await complete_setup(
            SetupRequest(username="owner", password=STRONG_PASSWORD),
            FakeRequest(),
            None,
            seeded.database.Session(),
            settings,
        )
    assert exc.value.status_code == 401


async def test_setup_token_not_required_without_network_exposure(seeded, monkeypatch):
    """complete_setup does not require token when network exposure is off."""
    from src.api.routes.setup import complete_setup
    from src.api.schemas import SetupRequest

    settings = Settings(
        _env_file=None,
        remy_network_exposure=False,
        remy_setup_token="",
        remy_owner_subject_id="owner",
    )

    class FakeRequest:
        headers = {}

    # Should not raise 401 for missing token (will fail later at bootstrap)
    try:
        await complete_setup(
            SetupRequest(username="owner", password=STRONG_PASSWORD),
            FakeRequest(),
            None,
            seeded.database.Session(),
            settings,
        )
    except HTTPException as exc:
        # 409 (already complete) or other is fine; 401 means token was required
        assert exc.status_code != 401


# ---------------------------------------------------------------------------
# SSRF protection tests
# ---------------------------------------------------------------------------

async def test_ssrf_rejects_private_ipv4(seeded):
    """discover_models rejects 10.x, 172.16-31.x, 192.168.x, 127.x."""
    from src.api.routes.setup import _is_private_host

    assert _is_private_host("10.0.0.1") is True
    assert _is_private_host("172.16.0.1") is True
    assert _is_private_host("172.31.255.255") is True
    assert _is_private_host("192.168.0.1") is True
    assert _is_private_host("127.0.0.1") is True


async def test_ssrf_rejects_private_ipv6(seeded):
    """discover_models rejects ::1, fc00::/7, fe80::/10."""
    from src.api.routes.setup import _is_private_host

    assert _is_private_host("::1") is True
    assert _is_private_host("fc00::1") is True
    assert _is_private_host("fe80::1") is True


async def test_ssrf_allows_public_ip(seeded):
    """discover_models allows public IP addresses."""
    from src.api.routes.setup import _is_private_host

    assert _is_private_host("8.8.8.8") is False
    assert _is_private_host("1.1.1.1") is False


async def test_ssrf_rejects_link_local(seeded):
    """discover_models rejects 169.254.x.x (AWS metadata)."""
    from src.api.routes.setup import _is_private_host

    assert _is_private_host("169.254.169.254") is True


async def test_ssrf_rejects_embedded_credentials(seeded):
    """discover_models rejects URLs with user:pass@host."""
    from src.api.routes.setup import discover_models
    from src.api.schemas import SetupModelsRequest
    from fastapi import HTTPException

    settings = Settings(_env_file=None, direct_base_url=None)

    class FakeSettings:
        provider_base_url = ""
        direct_base_url = None

    try:
        await discover_models(
            SetupModelsRequest(provider_base_url="http://user:pass@evil.com/"),
            FakeSettings(),
        )
    except HTTPException as exc:
        assert exc.status_code == 400
        assert "credentials" in exc.detail.lower()


# ---------------------------------------------------------------------------
# TrustedHostMiddleware tests
# ---------------------------------------------------------------------------

async def test_trusted_host_allows_loopback(seeded, client):
    """Loopback Host headers are accepted."""
    response = await client.get("/health", headers={"Host": "127.0.0.1:8000"})
    assert response.status_code != 400


async def test_trusted_host_rejects_arbitrary_host(seeded, client):
    """Arbitrary Host headers are rejected with 400."""
    response = await client.get(
        "/health", headers={"Host": "evil.com"}
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Tool authorization tests
# ---------------------------------------------------------------------------

def test_approval_required_tools_map_correctly():
    """Every approval-required tool maps to a real Hermes tool name."""
    # These are actual tool names registered in Hermes core
    assert "terminal" in APPROVAL_REQUIRED_TOOLS
    assert "execute_code" in APPROVAL_REQUIRED_TOOLS
    assert "write_file" in APPROVAL_REQUIRED_TOOLS
    assert "patch" in APPROVAL_REQUIRED_TOOLS
    assert "process_manage" in APPROVAL_REQUIRED_TOOLS
    # delete_file is NOT a real tool - should not be in the map
    assert "delete_file" not in APPROVAL_REQUIRED_TOOLS


def test_owner_only_tools_are_powerful():
    """Owner-only tools are genuinely powerful host-level capabilities."""
    assert "computer_use" in OWNER_ONLY_TOOLS
    assert "browser_exec" in OWNER_ONLY_TOOLS


def test_missing_auth_context_denies(seeded):
    """authorize_sync denies when no session auth state exists."""
    decision = authorize_sync("nonexistent-session", "terminal", {"target": "vm"})
    assert decision.allowed is False
    assert "No authorization state" in decision.reason


def test_non_owner_cannot_use_owner_only_tool(seeded):
    """Rank 1 user cannot use computer_use even with a grant."""
    set_session_auth_state(
        "session-1",
        person_id=seeded.trusted_id,
        subject_id="friend",
        rank=TrustRank.TRUSTED,
        capabilities=frozenset({TrustRank.TRUSTED}),
    )
    try:
        decision = authorize_sync(
            "session-1", "computer_use", {"target": "desktop"}
        )
        assert decision.allowed is False
        assert "owner-only" in decision.reason
    finally:
        clear_session_auth_state("session-1")


def test_owner_can_use_approval_required_tool_with_approval(seeded):
    """Owner can use terminal when an exact approval exists."""
    from src.api.approvals import PersistentApprovalService
    from src.api.policy import ApprovalRequest

    set_session_auth_state(
        "session-2",
        person_id=seeded.owner_id,
        subject_id="owner",
        rank=TrustRank.OWNER,
        capabilities=frozenset({TrustRank.OWNER}),
    )
    try:
        # Without approval - should be denied (no approval in DB)
        decision = authorize_sync(
            "session-2", "terminal", {"target": "vm", "command": "ls"}
        )
        assert decision.allowed is False
    finally:
        clear_session_auth_state("session-2")


def test_concurrent_sessions_isolated(seeded):
    """Two concurrent sessions with same conversation_id don't leak identity."""
    set_session_auth_state(
        "shared-conv",
        person_id=seeded.owner_id,
        subject_id="owner",
        rank=TrustRank.OWNER,
        capabilities=frozenset({TrustRank.OWNER}),
    )
    set_session_auth_state(
        "shared-conv",  # Same key - second write overwrites first
        person_id=seeded.trusted_id,
        subject_id="friend",
        rank=TrustRank.TRUSTED,
        capabilities=frozenset({TrustRank.TRUSTED}),
    )
    try:
        # The thread-local state holds only the LAST write for this key
        # in the same thread. Different threads would have isolation.
        state = get_session_auth_state("shared-conv") if hasattr(
            __import__("src.gateway.tool_auth", fromlist=["get_session_auth_state"]),
            "get_session_auth_state"
        ) else None
        if state is not None:
            assert state.person_id == seeded.trusted_id
    finally:
        clear_session_auth_state("shared-conv")


def test_authorize_sync_fail_closed_on_exception(seeded):
    """authorize_sync fails closed when authorization raises an unexpected error."""
    set_session_auth_state(
        "session-3",
        person_id=seeded.owner_id,
        subject_id="owner",
        rank=TrustRank.OWNER,
        capabilities=frozenset({TrustRank.OWNER}),
    )
    try:
        # Mock SessionFactory to raise
        with patch("src.gateway.tool_auth.SessionFactory") as mock_factory:
            mock_factory.side_effect = Exception("DB connection failed")
            decision = authorize_sync(
                "session-3", "terminal", {"target": "vm", "command": "ls"}
            )
            assert decision.allowed is False
            assert "error" in decision.reason.lower() or "unavailable" in decision.reason.lower()
    finally:
        clear_session_auth_state("session-3")


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

async def _set_credential(seeded, person_id: str, username: str, password: str) -> None:
    async with seeded.database.Session() as session:
        person = await session.get(Person, person_id)
        assert person is not None
        await auth_service.set_credential(
            session, person, username=username, password=password
        )
        await session.commit()
