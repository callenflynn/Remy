"""Owner-only administration for profiles, trust grants, ranks, and identities."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, add_audit_event
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.models import (
    AgentProfile,
    ConversationShare,
    Person,
    PersonExternalIdentity,
    TrustGrant,
    new_id,
    utc_now,
)
from src.api.policy import (
    PolicyUnavailable,
    authorize_grant_management,
    authorize_identity_management,
    authorize_profile_admin,
    authorize_rank_change,
)
from src.api.security import GRANTABLE_CAPABILITIES, Capability, Principal, TrustRank


async def _find_person(session: AsyncSession, person_id: str) -> Person:
    try:
        result = await session.execute(select(Person).where(Person.id == person_id))
        person = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Policy storage is unavailable.") from exc
    if person is None:
        raise ResourceNotFound("Person not found.")
    return person


def _parse_rank(value: int) -> TrustRank:
    try:
        rank = TrustRank(int(value))
    except ValueError as exc:
        raise InvalidRequest("Rank must be 0, 1, or 2.") from exc
    return rank


def _require_active_person(person: Person) -> None:
    if not person.is_active or person.revoked_at is not None:
        raise InvalidRequest("The target person is not active.")


async def create_person(
    session: AsyncSession,
    principal: Principal,
    *,
    subject_id: str,
    trust_rank: int = int(TrustRank.PUBLIC),
) -> Person:
    clean_subject = subject_id.strip()
    await authorize_identity_management(
        session,
        principal,
        action="identity.create.authorize",
        resource=f"person:{clean_subject or 'unknown'}",
    )
    if not clean_subject or len(clean_subject) > 128:
        raise InvalidRequest("Subject ID must be between 1 and 128 characters.")
    new_rank = _parse_rank(trust_rank)
    if new_rank == TrustRank.OWNER:
        raise InvalidRequest("Rank 0 is reserved for the configured owner.")
    try:
        result = await session.execute(
            select(Person).where(Person.subject_id == clean_subject)
        )
        existing = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Policy storage is unavailable.") from exc
    if existing is not None:
        raise InvalidRequest("A person with that subject ID already exists.")

    now = utc_now()
    person = Person(
        id=new_id(),
        subject_id=clean_subject,
        trust_rank=int(new_rank),
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    try:
        session.add(person)
        await session.flush()
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="identity.create",
            decision="allowed",
            resource=f"person:{person.id}",
            reason="Owner provisioned a person.",
            metadata={
                "person_id": person.id,
                "subject_id": clean_subject,
                "trust_rank": int(new_rank),
            },
        )
        await session.commit()
        await session.refresh(person)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise InvalidRequest("A person with that subject ID already exists.") from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Policy storage is unavailable.") from exc
    return person


async def list_people(session: AsyncSession, principal: Principal) -> list[Person]:
    await authorize_identity_management(
        session,
        principal,
        action="identity.list.authorize",
        resource="people",
    )
    try:
        result = await session.execute(
            select(Person).order_by(Person.created_at, Person.id)
        )
        return list(result.scalars())
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Policy storage is unavailable.") from exc


async def create_profile(
    session: AsyncSession,
    principal: Principal,
    *,
    name: str,
    owner_person_id: str | None = None,
    settings: dict[str, Any] | None = None,
) -> AgentProfile:
    target_person_id = owner_person_id or principal.person_id
    await authorize_profile_admin(
        session,
        principal,
        action="profile.create.authorize",
        resource=f"person:{target_person_id}",
    )
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 128:
        raise InvalidRequest("Profile name must be between 1 and 128 characters.")
    owner = await _find_person(session, target_person_id)
    _require_active_person(owner)
    try:
        settings_json = json.dumps(settings or {}, sort_keys=True, default=str)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("Profile settings must be JSON serializable.") from exc
    profile = AgentProfile(
        id=new_id(),
        owner_person_id=owner.id,
        name=clean_name,
        settings_json=settings_json,
        lifecycle_state="active",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    try:
        session.add(profile)
        await session.flush()
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="profile.create",
            decision="allowed",
            resource=f"profile:{profile.id}",
            reason="Owner created an agent profile.",
            metadata={"profile_id": profile.id, "owner_person_id": owner.id, "name": clean_name},
        )
        await session.commit()
        await session.refresh(profile)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Profile storage is unavailable.") from exc
    return profile


async def update_profile(
    session: AsyncSession,
    principal: Principal,
    *,
    profile_id: str,
    name: str | None = None,
    settings: dict[str, Any] | None = None,
    lifecycle_state: str | None = None,
) -> AgentProfile:
    await authorize_profile_admin(
        session,
        principal,
        action="profile.update.authorize",
        resource=f"profile:{profile_id}",
    )
    if name is None and settings is None and lifecycle_state is None:
        raise InvalidRequest("No profile changes were supplied.")
    try:
        result = await session.execute(
            select(AgentProfile).where(AgentProfile.id == profile_id)
        )
        profile = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Profile storage is unavailable.") from exc
    if profile is None:
        raise ResourceNotFound("Profile not found.")

    changed: list[str] = []
    if name is not None:
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 128:
            raise InvalidRequest("Profile name must be between 1 and 128 characters.")
        profile.name = clean_name
        changed.append("name")
    if settings is not None:
        try:
            profile.settings_json = json.dumps(settings, sort_keys=True, default=str)
        except (TypeError, ValueError) as exc:
            raise InvalidRequest("Profile settings must be JSON serializable.") from exc
        changed.append("settings")
    if lifecycle_state is not None:
        if lifecycle_state not in {"active", "disabled", "archived"}:
            raise InvalidRequest("Unknown profile lifecycle state.")
        profile.lifecycle_state = lifecycle_state
        changed.append("lifecycle_state")
    profile.updated_at = utc_now()
    try:
        await session.flush()
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="profile.update",
            decision="allowed",
            resource=f"profile:{profile.id}",
            reason="Owner updated an agent profile.",
            metadata={"profile_id": profile.id, "changed": changed},
        )
        await session.commit()
        await session.refresh(profile)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Profile storage is unavailable.") from exc
    return profile


async def list_profiles(
    session: AsyncSession,
    principal: Principal,
    *,
    owner_person_id: str | None = None,
) -> list[AgentProfile]:
    await authorize_profile_admin(
        session,
        principal,
        action="profile.list.authorize",
        resource="profiles",
    )
    try:
        statement = select(AgentProfile).order_by(AgentProfile.created_at, AgentProfile.id)
        if owner_person_id is not None:
            statement = statement.where(AgentProfile.owner_person_id == owner_person_id)
        result = await session.execute(statement)
        return list(result.scalars())
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Profile storage is unavailable.") from exc


async def create_grant(
    session: AsyncSession,
    principal: Principal,
    *,
    person_id: str,
    capability: str,
    resource_scope: str,
    reason: str,
) -> TrustGrant:
    await authorize_grant_management(
        session,
        principal,
        action="grant.manage",
        resource=f"person:{person_id}",
    )
    try:
        cap = Capability(capability)
    except ValueError as exc:
        raise InvalidRequest("Unknown capability.") from exc
    if cap not in GRANTABLE_CAPABILITIES:
        raise InvalidRequest("That capability cannot be granted to a rank-1 person.")
    clean_scope = resource_scope.strip()
    clean_reason = reason.strip()
    if not clean_scope or len(clean_scope) > 256:
        raise InvalidRequest("A resource scope is required.")
    if not clean_reason:
        raise InvalidRequest("A grant reason is required.")
    recipient = await _find_person(session, person_id)
    _require_active_person(recipient)
    if recipient.trust_rank != int(TrustRank.TRUSTED):
        raise InvalidRequest("Trust grants apply only to active rank-1 people.")

    grant = TrustGrant(
        id=new_id(),
        person_id=recipient.id,
        granted_by_person_id=principal.person_id,
        capability=cap.value,
        resource_scope=clean_scope,
        reason=clean_reason,
        created_at=utc_now(),
    )
    try:
        session.add(grant)
        await session.flush()
        event = await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="grant.create",
            decision="allowed",
            resource=f"grant:{grant.id}",
            reason=clean_reason,
            metadata={
                "grant_id": grant.id,
                "person_id": recipient.id,
                "granted_by_person_id": principal.person_id,
                "capability": cap.value,
                "resource_scope": clean_scope,
            },
        )
        grant.created_audit_event_id = event.id
        await session.commit()
        await session.refresh(grant)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Grant storage is unavailable.") from exc
    return grant


async def revoke_grant(
    session: AsyncSession,
    principal: Principal,
    *,
    grant_id: str,
    reason: str,
) -> TrustGrant:
    await authorize_grant_management(
        session,
        principal,
        action="grant.manage",
        resource=f"grant:{grant_id}",
    )
    clean_reason = reason.strip()
    if not clean_reason:
        raise InvalidRequest("A revocation reason is required.")
    try:
        result = await session.execute(select(TrustGrant).where(TrustGrant.id == grant_id))
        grant = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Grant storage is unavailable.") from exc
    if grant is None:
        raise ResourceNotFound("Grant not found.")
    if grant.revoked_at is not None:
        raise InvalidRequest("Grant is already revoked.")

    grant.revoked_at = utc_now()
    grant.revoked_by_person_id = principal.person_id
    grant.revocation_reason = clean_reason
    try:
        await session.flush()
        event = await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="grant.revoke",
            decision="allowed",
            resource=f"grant:{grant.id}",
            reason=clean_reason,
            metadata={
                "grant_id": grant.id,
                "person_id": grant.person_id,
                "capability": grant.capability,
                "resource_scope": grant.resource_scope,
                "revoked_by_person_id": principal.person_id,
            },
        )
        grant.revoked_audit_event_id = event.id
        await session.commit()
        await session.refresh(grant)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Grant storage is unavailable.") from exc
    return grant


async def change_rank(
    session: AsyncSession,
    principal: Principal,
    *,
    person_id: str,
    rank: int,
    reason: str,
) -> Person:
    await authorize_rank_change(
        session,
        principal,
        action="identity.rank_change.authorize",
        resource=f"person:{person_id}",
    )
    new_rank = _parse_rank(rank)
    if new_rank == TrustRank.OWNER:
        raise InvalidRequest("Rank 0 is reserved for the configured owner.")
    clean_reason = reason.strip()
    if not clean_reason:
        raise InvalidRequest("A rank-change reason is required.")
    person = await _find_person(session, person_id)
    if person.id == principal.person_id:
        raise InvalidRequest("The owner cannot change their own rank.")
    if person.trust_rank == int(TrustRank.OWNER):
        raise InvalidRequest("The owner rank cannot be changed.")
    _require_active_person(person)
    old_rank = person.trust_rank
    if old_rank == int(new_rank):
        raise InvalidRequest("The person already has that rank.")

    person.trust_rank = int(new_rank)
    person.updated_at = utc_now()
    revoked_grant_ids: list[str] = []
    revoked_share_ids: list[str] = []
    now = utc_now()
    try:
        if new_rank == TrustRank.PUBLIC:
            result = await session.execute(
                select(TrustGrant).where(
                    TrustGrant.person_id == person.id,
                    TrustGrant.revoked_at.is_(None),
                )
            )
            for grant in result.scalars():
                grant.revoked_at = now
                grant.revoked_by_person_id = principal.person_id
                grant.revocation_reason = f"Revoked by rank demotion: {clean_reason}"
                await session.flush()
                event = await add_audit_event(
                    session,
                    actor_id=principal.person_id,
                    action="grant.revoke",
                    decision="allowed",
                    resource=f"grant:{grant.id}",
                    reason=grant.revocation_reason,
                    metadata={
                        "grant_id": grant.id,
                        "person_id": grant.person_id,
                        "capability": grant.capability,
                        "resource_scope": grant.resource_scope,
                        "auto_demotion": True,
                    },
                )
                grant.revoked_audit_event_id = event.id
                revoked_grant_ids.append(grant.id)
            share_result = await session.execute(
                select(ConversationShare).where(
                    or_(
                        ConversationShare.created_by_person_id == person.id,
                        ConversationShare.shared_with_person_id == person.id,
                    ),
                    ConversationShare.revoked_at.is_(None),
                )
            )
            for share in share_result.scalars():
                share.revoked_at = now
                share.revoked_by_person_id = principal.person_id
                share.revocation_reason = f"Revoked by rank demotion: {clean_reason}"
                await session.flush()
                event = await add_audit_event(
                    session,
                    actor_id=principal.person_id,
                    action="conversation.share.revoke",
                    decision="allowed",
                    resource=f"conversation_share:{share.id}",
                    reason=share.revocation_reason,
                    metadata={
                        "share_id": share.id,
                        "conversation_id": share.conversation_id,
                        "shared_with_person_id": share.shared_with_person_id,
                        "access_level": share.access_level,
                        "revoked_by_person_id": principal.person_id,
                        "auto_demotion": True,
                    },
                )
                share.revoked_audit_event_id = event.id
                revoked_share_ids.append(share.id)
        await session.flush()
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="identity.rank_change",
            decision="allowed",
            resource=f"person:{person.id}",
            reason=clean_reason,
            metadata={
                "person_id": person.id,
                "old_rank": old_rank,
                "new_rank": int(new_rank),
                "revoked_grant_ids": revoked_grant_ids,
                "revoked_share_ids": revoked_share_ids,
            },
        )
        await session.commit()
        await session.refresh(person)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Policy storage is unavailable.") from exc
    return person


async def revoke_person(
    session: AsyncSession,
    principal: Principal,
    *,
    person_id: str,
    reason: str,
) -> Person:
    await authorize_identity_management(
        session,
        principal,
        action="identity.revoke.authorize",
        resource=f"person:{person_id}",
    )
    clean_reason = reason.strip()
    if not clean_reason:
        raise InvalidRequest("A revocation reason is required.")
    person = await _find_person(session, person_id)
    if person.id == principal.person_id:
        raise InvalidRequest("The owner cannot revoke their own identity.")
    if person.trust_rank == int(TrustRank.OWNER):
        raise InvalidRequest("The owner identity cannot be revoked here.")
    was_active = person.is_active and person.revoked_at is None
    now = utc_now()
    if was_active:
        person.is_active = False
        person.revoked_at = now
        person.updated_at = now
    revoked_grant_ids: list[str] = []
    revoked_share_ids: list[str] = []
    try:
        result = await session.execute(
            select(TrustGrant).where(
                TrustGrant.person_id == person.id,
                TrustGrant.revoked_at.is_(None),
            )
        )
        active_grants = list(result.scalars())
        share_result = await session.execute(
            select(ConversationShare).where(
                or_(
                    ConversationShare.created_by_person_id == person.id,
                    ConversationShare.shared_with_person_id == person.id,
                ),
                ConversationShare.revoked_at.is_(None),
            )
        )
        active_shares = list(share_result.scalars())
        if not was_active and not active_grants and not active_shares:
            return person
        for grant in active_grants:
            grant.revoked_at = now
            grant.revoked_by_person_id = principal.person_id
            grant.revocation_reason = f"Revoked by identity revocation: {clean_reason}"
            await session.flush()
            event = await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="grant.revoke",
                decision="allowed",
                resource=f"grant:{grant.id}",
                reason=grant.revocation_reason,
                metadata={
                    "grant_id": grant.id,
                    "person_id": grant.person_id,
                    "capability": grant.capability,
                    "resource_scope": grant.resource_scope,
                    "revoked_by_person_id": principal.person_id,
                    "auto_person_revocation": True,
                },
            )
            grant.revoked_audit_event_id = event.id
            revoked_grant_ids.append(grant.id)
        for share in active_shares:
            share.revoked_at = now
            share.revoked_by_person_id = principal.person_id
            share.revocation_reason = f"Revoked by identity revocation: {clean_reason}"
            await session.flush()
            event = await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="conversation.share.revoke",
                decision="allowed",
                resource=f"conversation_share:{share.id}",
                reason=share.revocation_reason,
                metadata={
                    "share_id": share.id,
                    "conversation_id": share.conversation_id,
                    "shared_with_person_id": share.shared_with_person_id,
                    "access_level": share.access_level,
                    "revoked_by_person_id": principal.person_id,
                    "auto_person_revocation": True,
                },
            )
            share.revoked_audit_event_id = event.id
            revoked_share_ids.append(share.id)
        if was_active:
            await session.flush()
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="identity.revoke",
                decision="allowed",
                resource=f"person:{person.id}",
                reason=clean_reason,
                metadata={
                    "person_id": person.id,
                    "subject_id": person.subject_id,
                    "revoked_grant_ids": revoked_grant_ids,
                    "revoked_share_ids": revoked_share_ids,
                },
            )
        await session.commit()
        await session.refresh(person)
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Policy storage is unavailable.") from exc
    return person


async def link_external_identity(
    session: AsyncSession,
    principal: Principal,
    *,
    person_id: str,
    connector: str,
    external_id: str,
) -> PersonExternalIdentity:
    await authorize_identity_management(
        session,
        principal,
        action="identity.link_external.authorize",
        resource=f"person:{person_id}",
    )
    clean_connector = connector.strip()
    clean_external_id = external_id.strip()
    if not clean_connector or not clean_external_id:
        raise InvalidRequest("Connector and external ID are required.")
    person = await _find_person(session, person_id)
    _require_active_person(person)
    link = PersonExternalIdentity(
        id=new_id(),
        person_id=person.id,
        connector=clean_connector,
        external_id=clean_external_id,
        linked_by_person_id=principal.person_id,
        linked_at=utc_now(),
    )
    try:
        session.add(link)
        await session.flush()
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="identity.link_external",
            decision="allowed",
            resource=f"external_identity:{clean_connector}:{clean_external_id}",
            reason="Owner explicitly linked an external identifier.",
            metadata={"person_id": person.id, "connector": clean_connector},
        )
        await session.commit()
        await session.refresh(link)
    except IntegrityError as exc:
        await session.rollback()
        raise InvalidRequest("That external identity is already linked.") from exc
    except AuditUnavailable as exc:
        await session.rollback()
        raise PolicyUnavailable(str(exc)) from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Identity storage is unavailable.") from exc
    return link
