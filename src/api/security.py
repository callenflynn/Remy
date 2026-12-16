"""Authenticated identity and fail-closed trust-rank enforcement for Remy.

The model never chooses an identity. A deployment-configured bearer token maps
to a subject ID; the subject must exist as an active Person in policy storage.
Rank, revocation state, and rank-1 grants come from that storage, never from
claims in message content, headers, or display names.
"""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, record_audit
from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.models import Person, TrustGrant, utc_now


class TrustRank(IntEnum):
    OWNER = 0
    TRUSTED = 1
    PUBLIC = 2


class Capability(str, Enum):
    CHAT = "chat"
    MEMORY_READ = "memory:read"
    MEMORY_WRITE = "memory:write"
    TOOLS = "tools"
    TERMINAL = "terminal"
    FILES = "files"
    CALENDAR = "calendar"
    CODE = "code"
    EXTERNAL_MESSAGE = "external_message"
    DELEGATION = "delegation"
    PROFILE_ADMIN = "profile:admin"
    GRANT_MANAGE = "grant:manage"
    RANK_CHANGE = "rank:change"
    IDENTITY_MANAGE = "identity:manage"
    APPROVAL_MANAGE = "approval:manage"
    CRON = "cron"


OWNER_ONLY_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.PROFILE_ADMIN,
        Capability.GRANT_MANAGE,
        Capability.RANK_CHANGE,
        Capability.IDENTITY_MANAGE,
        Capability.APPROVAL_MANAGE,
        Capability.CRON,
    }
)

GRANTABLE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.MEMORY_READ,
        Capability.MEMORY_WRITE,
        Capability.TOOLS,
        Capability.TERMINAL,
        Capability.FILES,
        Capability.CALENDAR,
        Capability.CODE,
        Capability.EXTERNAL_MESSAGE,
        Capability.DELEGATION,
    }
)

ALL_CAPABILITIES: frozenset[Capability] = frozenset(Capability)


@dataclass(frozen=True)
class Principal:
    person_id: str
    subject_id: str
    rank: TrustRank
    capabilities: frozenset[Capability]
    auth_source: str = "bearer"
    delegated_from_person_id: str | None = None

    @property
    def is_delegated(self) -> bool:
        return self.delegated_from_person_id is not None

    def can(self, capability: Capability | str) -> bool:
        try:
            cap = Capability(capability)
        except ValueError:
            return False
        return cap in self.capabilities


@dataclass(frozen=True)
class Credential:
    subject_id: str
    rank_cap: TrustRank
    auth_source: str


class IdentityUnavailable(RuntimeError):
    """Raised when identity or policy storage cannot be used safely."""


class IdentityRejected(PermissionError):
    """Raised when an authenticated subject is not an active provisioned person."""

    def __init__(self, subject_id: str, message: str) -> None:
        super().__init__(message)
        self.subject_id = subject_id


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=message,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=message)


def _service_unavailable(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=message)


def _compare(provided: str, expected: str | None) -> bool:
    return bool(expected) and hmac.compare_digest(provided.encode(), expected.encode())


def _trusted_entries(settings: Settings) -> list[tuple[str, Credential]]:
    raw_text = (settings.remy_trusted_tokens_json or "[]").strip() or "[]"
    try:
        raw: Any = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise IdentityUnavailable("Trusted-token configuration is invalid.") from exc
    if not isinstance(raw, list):
        raise IdentityUnavailable("Trusted-token configuration must be a list.")

    principals: list[tuple[str, Credential]] = []
    seen_tokens: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise IdentityUnavailable("Trusted-token entries must be objects.")
        token = entry.get("token")
        subject_id = entry.get("subject_id")
        if not isinstance(token, str) or not token:
            raise IdentityUnavailable("Every trusted principal needs a token.")
        if not isinstance(subject_id, str) or not subject_id:
            raise IdentityUnavailable("Every trusted principal needs a subject_id.")
        if "capabilities" in entry and entry.get("capabilities") != []:
            raise IdentityUnavailable(
                "Trusted-token capabilities must be granted as scoped trust grants, "
                "not in token configuration."
            )
        if any(_compare(token, seen) for seen in seen_tokens):
            raise IdentityUnavailable("Duplicate trusted token configuration.")
        if _compare(token, settings.remy_owner_token):
            raise IdentityUnavailable("Trusted and owner credentials must be distinct.")
        if _compare(token, settings.remy_public_token):
            raise IdentityUnavailable("Trusted and public credentials must be distinct.")
        seen_tokens.append(token)
        principals.append(
            (
                token,
                Credential(
                    subject_id=subject_id,
                    rank_cap=TrustRank.TRUSTED,
                    auth_source="configured_trusted_token",
                ),
            )
        )
    return principals


def resolve_credential(authorization: str | None, settings: Settings) -> Credential:
    """Map a deployment-configured bearer token to a subject ID.

    This step authenticates the credential. It does not choose a trust rank or
    read capabilities from the request.
    """
    if not settings.remy_owner_token:
        raise IdentityUnavailable("Owner authentication is not configured.")
    if settings.remy_public_token and _compare(settings.remy_public_token, settings.remy_owner_token):
        raise IdentityUnavailable("Owner and public credentials must be distinct.")

    trusted = _trusted_entries(settings)

    if not authorization or not authorization.startswith("Bearer "):
        raise _unauthorized("A bearer credential is required.")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise _unauthorized("A bearer credential is required.")

    if _compare(token, settings.remy_owner_token):
        return Credential(
            subject_id=settings.remy_owner_subject_id,
            rank_cap=TrustRank.OWNER,
            auth_source="configured_owner_token",
        )

    for configured, credential in trusted:
        if _compare(token, configured):
            return credential

    if _compare(token, settings.remy_public_token):
        return Credential(
            subject_id=settings.remy_public_subject_id,
            rank_cap=TrustRank.PUBLIC,
            auth_source="configured_public_token",
        )
    raise _unauthorized("The bearer credential is not recognized.")


async def load_active_grants(session: AsyncSession, person_id: str) -> list[TrustGrant]:
    """Load unrevoked grants issued by an active rank-0 owner."""
    try:
        result = await session.execute(
            select(TrustGrant)
            .join(Person, TrustGrant.granted_by_person_id == Person.id)
            .where(
                TrustGrant.person_id == person_id,
                TrustGrant.revoked_at.is_(None),
                Person.is_active.is_(True),
                Person.revoked_at.is_(None),
                Person.trust_rank == int(TrustRank.OWNER),
            )
        )
        return list(result.scalars())
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable(
            "Grant and revocation storage is unavailable; the action was denied."
        ) from exc


def derive_capabilities(
    rank: TrustRank,
    grants: list[TrustGrant],
    delegated_capabilities: frozenset[Capability] | None = None,
) -> set[Capability]:
    """Derive capabilities for a rank from active grants and delegation limits."""
    if rank == TrustRank.OWNER:
        capabilities = set(ALL_CAPABILITIES)
    elif rank == TrustRank.TRUSTED:
        capabilities = {Capability.CHAT}
        for grant in grants:
            try:
                capability = Capability(grant.capability)
            except ValueError:
                continue
            if capability in GRANTABLE_CAPABILITIES:
                capabilities.add(capability)
    else:
        capabilities = {Capability.CHAT}
    if delegated_capabilities is not None:
        capabilities &= set(delegated_capabilities)
    return capabilities


async def resolve_principal(
    session: AsyncSession,
    authorization: str | None,
    settings: Settings,
) -> Principal:
    """Resolve an authenticated credential into an active Person and rank."""
    credential = resolve_credential(authorization, settings)

    try:
        result = await session.execute(
            select(Person).where(Person.subject_id == credential.subject_id)
        )
        person = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable(
            "Identity storage is unavailable; the action was denied."
        ) from exc

    if person is None:
        raise IdentityRejected(
            credential.subject_id, "The authenticated identity is not provisioned."
        )
    if not person.is_active or person.revoked_at is not None:
        raise IdentityRejected(credential.subject_id, "This identity has been revoked.")

    if credential.rank_cap == TrustRank.OWNER:
        if person.trust_rank != int(TrustRank.OWNER):
            raise IdentityRejected(
                credential.subject_id, "The owner credential does not match an owner person."
            )
        effective_rank = TrustRank.OWNER
    else:
        effective_rank = TrustRank(max(int(person.trust_rank), int(credential.rank_cap)))

    grants: list[TrustGrant] = []
    if effective_rank == TrustRank.TRUSTED:
        grants = await load_active_grants(session, person.id)
    capabilities = derive_capabilities(effective_rank, grants)

    return Principal(
        person_id=person.id,
        subject_id=person.subject_id,
        rank=effective_rank,
        capabilities=frozenset(capabilities),
        auth_source=credential.auth_source,
    )


async def principal_for_person(
    session: AsyncSession, person: Person, *, auth_source: str = "session"
) -> Principal:
    """Build a principal from stored rank and active grants for a Person row."""
    if not person.is_active or person.revoked_at is not None:
        raise IdentityRejected(person.subject_id, "This identity has been revoked.")
    try:
        effective_rank = TrustRank(int(person.trust_rank))
    except ValueError as exc:
        raise IdentityUnavailable("Stored trust rank is invalid.") from exc
    grants: list[TrustGrant] = []
    if effective_rank == TrustRank.TRUSTED:
        grants = await load_active_grants(session, person.id)
    capabilities = derive_capabilities(effective_rank, grants)
    return Principal(
        person_id=person.id,
        subject_id=person.subject_id,
        rank=effective_rank,
        capabilities=frozenset(capabilities),
        auth_source=auth_source,
    )


async def resolve_session_principal(
    session: AsyncSession, token: str, settings: Settings
) -> Principal:
    """Resolve an opaque session cookie into an active Person and current capabilities."""
    from src.api.auth import find_session

    found = await find_session(session, token)
    if found is None:
        raise _unauthorized("The session is invalid or expired.")
    person, _person_session = found
    if not person.is_active or person.revoked_at is not None:
        raise IdentityRejected(person.subject_id, "This identity has been revoked.")
    return await principal_for_person(session, person, auth_source="session")


async def bootstrap_people(session: AsyncSession, settings: Settings | None = None) -> None:
    """Create the configured owner and public Person rows when missing."""
    resolved = settings or get_settings()
    if resolved.remy_owner_subject_id == resolved.remy_public_subject_id:
        raise IdentityUnavailable("Owner and public subject IDs must be distinct.")
    try:
        for subject_id, rank in (
            (resolved.remy_owner_subject_id, int(TrustRank.OWNER)),
            (resolved.remy_public_subject_id, int(TrustRank.PUBLIC)),
        ):
            result = await session.execute(
                select(Person).where(Person.subject_id == subject_id)
            )
            if result.scalar_one_or_none() is None:
                session.add(
                    Person(
                        subject_id=subject_id,
                        trust_rank=rank,
                        is_active=True,
                        created_at=utc_now(),
                        updated_at=utc_now(),
                    )
                )
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Identity bootstrap failed.") from exc
    from src.api.auth import bootstrap_owner_credential

    await bootstrap_owner_credential(session, resolved)


async def authenticated_principal(
    request: Request,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> Principal:
    """FastAPI dependency resolving bearer tokens or an opaque session cookie."""
    try:
        if authorization is not None:
            return await resolve_principal(session, authorization, settings)
        cookie_token = request.cookies.get(settings.remy_session_cookie_name)
        if cookie_token:
            return await resolve_session_principal(session, cookie_token, settings)
        raise _unauthorized("A bearer credential is required.")
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            try:
                await record_audit(
                    session,
                    actor_id="anonymous",
                    action="authenticate",
                    decision="denied",
                    resource="identity",
                    reason=str(exc.detail),
                )
            except AuditUnavailable as audit_exc:
                raise _service_unavailable(str(audit_exc)) from audit_exc
        raise
    except IdentityUnavailable as exc:
        raise _service_unavailable(str(exc)) from exc
    except IdentityRejected as exc:
        try:
            await record_audit(
                session,
                actor_id=exc.subject_id,
                action="authenticate",
                decision="denied",
                resource="identity",
                reason=str(exc),
            )
        except AuditUnavailable as audit_exc:
            raise _service_unavailable(str(audit_exc)) from audit_exc
        raise _forbidden(str(exc)) from exc
