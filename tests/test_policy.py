from __future__ import annotations

import pytest

from src.api.models import Person, TrustGrant, new_id, utc_now
from src.api.policy import (
    ApprovalRequest,
    PolicyDenied,
    PolicyUnavailable,
    authorize,
    authorize_calendar_access,
    authorize_code_assistance,
    authorize_collection,
    authorize_delegation,
    authorize_external_message,
    authorize_file_access,
    authorize_grant_management,
    authorize_identity_management,
    authorize_memory_read,
    authorize_memory_write,
    authorize_profile_admin,
    authorize_public_chat,
    authorize_rank_change,
    authorize_terminal_use,
    authorize_tool_invocation,
)
from tests.support import audit_events, metadata, principal_for


async def _insert_grant(
    database, person_id: str, granted_by: str, capability: str, scope: str
) -> str:
    grant = TrustGrant(
        id=new_id(),
        person_id=person_id,
        granted_by_person_id=granted_by,
        capability=capability,
        resource_scope=scope,
        reason="test grant",
        created_at=utc_now(),
    )
    async with database.Session() as session:
        session.add(grant)
        await session.commit()
    return grant.id


async def test_rank_two_is_denied_private_and_action_capabilities(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "public-secret")
    calls = [
        lambda s: authorize_memory_read(s, principal, "conv-1"),
        lambda s: authorize_memory_write(s, principal, conversation_id="conv-1"),
        lambda s: authorize_tool_invocation(s, principal, "search"),
        lambda s: authorize_terminal_use(
            s, principal, "vm", approval_required=False
        ),
        lambda s: authorize_file_access(s, principal, "/etc/passwd"),
        lambda s: authorize_calendar_access(s, principal, "primary"),
        lambda s: authorize_code_assistance(s, principal, "project"),
        lambda s: authorize_external_message(
            s, principal, channel="discord", recipient="someone"
        ),
        lambda s: authorize_delegation(s, principal),
        lambda s: authorize_profile_admin(s, principal),
        lambda s: authorize_grant_management(s, principal),
        lambda s: authorize_rank_change(s, principal),
        lambda s: authorize_identity_management(s, principal),
    ]
    async with seeded.database.Session() as session:
        for call in calls:
            with pytest.raises(PolicyDenied):
                await call(session)
        await authorize_public_chat(session, principal)
    denied = await audit_events(seeded.database, actor_id=seeded.public_id, decision="denied")
    assert len(denied) >= len(calls)


async def test_rank_one_requires_matching_capability_and_scope(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "friend-secret")
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyDenied):
            await authorize_calendar_access(session, principal, "primary")

    await _insert_grant(seeded.database, seeded.trusted_id, seeded.owner_id, "calendar", "calendar:primary")
    async with seeded.database.Session() as session:
        await authorize_calendar_access(session, principal, "primary")
        for substituted in ("private", "primary:extra", "primary/../private"):
            with pytest.raises(PolicyDenied):
                await authorize_calendar_access(session, principal, substituted)
        with pytest.raises(PolicyDenied):
            await authorize_file_access(session, principal, "/tmp/file")


async def test_owner_has_all_named_capabilities(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "owner-secret")
    async with seeded.database.Session() as session:
        await authorize_tool_invocation(session, principal, "search")
        await authorize_terminal_use(session, principal, "vm", approval_required=False)
        await authorize_file_access(session, principal, "/tmp/file")
        await authorize_calendar_access(session, principal, "primary", mode="write")
        await authorize_code_assistance(session, principal, "project")
        await authorize_profile_admin(session, principal)
        await authorize_grant_management(session, principal)
        await authorize_rank_change(session, principal)
        await authorize_identity_management(session, principal)


class _Approval:
    def __init__(self, result: bool | Exception) -> None:
        self.result = result

    async def approve(self, request: ApprovalRequest) -> bool:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def test_unavailable_or_rejected_approval_fails_closed(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "owner-secret")
    hash_one = "hash-one"
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyDenied):
            await authorize_terminal_use(
                session, principal, "vm", approval=_Approval(True)
            )
        with pytest.raises(PolicyUnavailable):
            await authorize_terminal_use(
                session, principal, "vm", command_hash=hash_one
            )
        with pytest.raises(PolicyUnavailable):
            await authorize_terminal_use(
                session,
                principal,
                "vm",
                approval=_Approval(RuntimeError("down")),
                command_hash=hash_one,
            )
        with pytest.raises(PolicyDenied):
            await authorize_terminal_use(
                session,
                principal,
                "vm",
                approval=_Approval(False),
                command_hash=hash_one,
            )
        await authorize_terminal_use(
            session,
            principal,
            "vm",
            approval=_Approval(True),
            command_hash=hash_one,
        )
        with pytest.raises(PolicyDenied):
            await authorize_external_message(
                session, principal, channel="discord", recipient="friend"
            )
        with pytest.raises(PolicyUnavailable):
            await authorize_external_message(
                session,
                principal,
                channel="discord",
                recipient="friend",
                content_hash=hash_one,
            )
        await authorize_external_message(
            session,
            principal,
            channel="discord",
            recipient="friend",
            content_hash=hash_one,
            approval=_Approval(True),
        )
    denied = await audit_events(seeded.database, actor_id=seeded.owner_id, decision="denied")
    assert any(event.action == "terminal.execute" for event in denied)
    assert any(
        event.action == "terminal.execute"
        and "exact command hash" in event.reason
        for event in denied
    )
    assert any(
        event.action == "external_message.send"
        and "exact content hash" in event.reason
        for event in denied
    )


async def test_delegation_cannot_elevate_rank_or_capabilities(seeded) -> None:
    friend = await principal_for(seeded.database, seeded.settings, "friend-secret")
    await _insert_grant(seeded.database, seeded.trusted_id, seeded.owner_id, "delegation", "delegation:subagent")
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyDenied):
            await authorize_delegation(session, friend, requested_rank=0)
        with pytest.raises(PolicyDenied):
            await authorize_delegation(
                session, friend, requested_capabilities=["memory:read"]
            )
        delegated = await authorize_delegation(session, friend)
        assert int(delegated.rank) >= 1
        assert "memory:read" not in {cap.value for cap in delegated.capabilities}

    owner = await principal_for(seeded.database, seeded.settings, "owner-secret")
    async with seeded.database.Session() as session:
        down = await authorize_delegation(session, owner, requested_rank=2)
        assert int(down.rank) == 2
        assert {cap.value for cap in down.capabilities} == {"chat"}
        with pytest.raises(PolicyDenied):
            await authorize_memory_read(session, down, "conv-1")


async def test_stale_principal_loses_access_after_grant_revocation_and_demotion(
    seeded,
) -> None:
    friend = await principal_for(seeded.database, seeded.settings, "friend-secret")
    first_grant = await _insert_grant(
        seeded.database, seeded.trusted_id, seeded.owner_id, "calendar", "calendar:primary"
    )
    async with seeded.database.Session() as session:
        await authorize_calendar_access(session, friend, "primary")
    async with seeded.database.Session() as session:
        grant = await session.get(TrustGrant, first_grant)
        assert grant is not None
        grant.revoked_at = utc_now()
        await session.commit()
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyDenied):
            await authorize_calendar_access(session, friend, "primary")

    await _insert_grant(
        seeded.database, seeded.trusted_id, seeded.owner_id, "calendar", "calendar:primary"
    )
    async with seeded.database.Session() as session:
        person = await session.get(Person, seeded.trusted_id)
        assert person is not None
        person.trust_rank = 2
        await session.commit()
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyDenied):
            await authorize_calendar_access(session, friend, "primary")


async def test_stale_principal_is_denied_after_person_revocation(seeded) -> None:
    friend = await principal_for(seeded.database, seeded.settings, "friend-secret")
    async with seeded.database.Session() as session:
        person = await session.get(Person, seeded.trusted_id)
        assert person is not None
        person.is_active = False
        person.revoked_at = utc_now()
        await session.commit()
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyDenied):
            await authorize_public_chat(session, friend)


async def test_owner_only_grant_and_unknown_capability_are_denied_and_audited(
    seeded,
) -> None:
    await _insert_grant(
        seeded.database, seeded.trusted_id, seeded.owner_id, "profile:admin", "profiles"
    )
    friend = await principal_for(seeded.database, seeded.settings, "friend-secret")
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyDenied):
            await authorize_profile_admin(session, friend)
        with pytest.raises(PolicyDenied):
            await authorize(session, friend, "not:real", resource="unknown:resource", action="unknown.action")
        with pytest.raises(PolicyDenied):
            await authorize_collection(
                session,
                friend,
                "not:real",
                resource="unknown:collection",
                action="unknown.collection",
            )
        with pytest.raises(PolicyDenied):
            await authorize_file_access(session, friend, "/tmp/x", mode="overwrite")
        with pytest.raises(PolicyDenied):
            await authorize_calendar_access(session, friend, "primary", mode="delete")

    unknown = await audit_events(
        seeded.database, action="unknown.action", decision="denied"
    )
    assert len(unknown) == 1
    assert metadata(unknown[0])["unknown_capability"] == "not:real"
    collection = await audit_events(
        seeded.database, action="unknown.collection", decision="denied"
    )
    assert len(collection) == 1
    assert (
        await audit_events(seeded.database, action="file.access", decision="denied")
    )
    assert (
        await audit_events(seeded.database, action="calendar.access", decision="denied")
    )


async def test_missing_grant_storage_denies_rank_one(seeded) -> None:
    principal = await principal_for(seeded.database, seeded.settings, "friend-secret")
    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE trust_grants")
    async with seeded.database.Session() as session:
        with pytest.raises(PolicyUnavailable):
            await authorize_calendar_access(session, principal, "primary")
