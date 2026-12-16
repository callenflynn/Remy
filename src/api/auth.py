"""Per-person password login, opaque sessions, and credential provisioning.

Passwords are hashed with stdlib scrypt and a random salt. Session cookies carry
random opaque tokens; only SHA-256 hashes are stored in the database. Missing or
invalid credential/session storage fails closed.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.config import Settings
from src.api.errors import InvalidRequest
from src.api.models import Person, PersonCredential, PersonSession, new_id, utc_now
from src.api.security import IdentityUnavailable

USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 256
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_MAXMEM = 64 * 1024 * 1024


def normalize_username(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidRequest("A username is required.")
    clean = value.strip().lower()
    if not USERNAME_PATTERN.fullmatch(clean):
        raise InvalidRequest(
            "Username must be 2-64 characters of lowercase letters, numbers, dots, dashes, or underscores."
        )
    return clean


def validate_password(value: str) -> str:
    if not isinstance(value, str) or len(value) < MIN_PASSWORD_LENGTH:
        raise InvalidRequest(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
        )
    if len(value) > MAX_PASSWORD_LENGTH:
        raise InvalidRequest(f"Password must be at most {MAX_PASSWORD_LENGTH} characters.")
    return value


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=_SCRYPT_DKLEN,
    )


def hash_password(password: str) -> str:
    validated = validate_password(password)
    salt = secrets.token_bytes(16)
    digest = _derive(validated, salt)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


_DUMMY_HASH = hash_password("remy-dummy-password-never-used")


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n_raw, r_raw, p_raw, salt_hex, digest_hex = encoded.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_raw), int(r_raw), int(p_raw)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        if (n, r, p) != (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P):
            return False
        provided = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=_SCRYPT_MAXMEM,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(provided, expected)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def authenticate(
    session: AsyncSession, username: str, password: str
) -> Person | None:
    try:
        clean_username = normalize_username(username)
    except InvalidRequest:
        verify_password(password, _DUMMY_HASH)
        return None
    try:
        result = await session.execute(
            select(PersonCredential, Person)
            .join(Person, PersonCredential.person_id == Person.id)
            .where(PersonCredential.username == clean_username)
        )
        row = result.one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable(
            "Credential storage is unavailable; login was denied."
        ) from exc
    if row is None:
        verify_password(password, _DUMMY_HASH)
        return None
    credential, person = row
    if not verify_password(password, credential.password_hash):
        return None
    if not person.is_active or person.revoked_at is not None:
        return None
    return person


async def create_session(
    session: AsyncSession, person: Person, settings: Settings
) -> tuple[str, PersonSession]:
    token = secrets.token_urlsafe(48)
    now = utc_now()
    record = PersonSession(
        id=new_id(),
        person_id=person.id,
        token_hash=_token_hash(token),
        created_at=now,
        expires_at=now + timedelta(seconds=settings.remy_session_ttl_seconds),
    )
    session.add(record)
    await session.flush()
    return token, record


async def find_session(
    session: AsyncSession, token: str
) -> tuple[Person, PersonSession] | None:
    if not token or len(token) > 256:
        return None
    try:
        result = await session.execute(
            select(PersonSession, Person)
            .join(Person, PersonSession.person_id == Person.id)
            .where(
                PersonSession.token_hash == _token_hash(token),
                PersonSession.revoked_at.is_(None),
                PersonSession.expires_at > utc_now(),
            )
        )
        row = result.one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Session storage is unavailable; login was denied.") from exc
    if row is None:
        return None
    person_session, person = row
    return person, person_session


async def revoke_session_token(session: AsyncSession, token: str) -> Person | None:
    found = await find_session(session, token)
    if found is None:
        return None
    person, person_session = found
    person_session.revoked_at = utc_now()
    await session.flush()
    return person


async def revoke_person_sessions(session: AsyncSession, person_id: str) -> None:
    await session.execute(
        update(PersonSession)
        .where(PersonSession.person_id == person_id, PersonSession.revoked_at.is_(None))
        .values(revoked_at=utc_now())
    )


async def set_credential(
    session: AsyncSession,
    person: Person,
    *,
    username: str,
    password: str,
) -> PersonCredential:
    clean_username = normalize_username(username)
    password_hash = hash_password(password)
    now = utc_now()
    try:
        result = await session.execute(
            select(PersonCredential).where(PersonCredential.person_id == person.id)
        )
        credential = result.scalar_one_or_none()
        collision = await session.execute(
            select(PersonCredential.person_id).where(
                PersonCredential.username == clean_username
            )
        )
        existing_owner = collision.scalar_one_or_none()
        if existing_owner is not None and existing_owner != person.id:
            raise InvalidRequest("That username is already in use.")
        if credential is None:
            credential = PersonCredential(
                person_id=person.id,
                username=clean_username,
                password_hash=password_hash,
                password_changed_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(credential)
        else:
            credential.username = clean_username
            credential.password_hash = password_hash
            credential.password_changed_at = now
            credential.updated_at = now
        await revoke_person_sessions(session, person.id)
        await session.flush()
        return credential
    except InvalidRequest:
        await session.rollback()
        raise
    except IntegrityError as exc:
        await session.rollback()
        raise InvalidRequest("That username is already in use.") from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Credential storage is unavailable.") from exc


async def bootstrap_owner_credential(
    session: AsyncSession, settings: Settings
) -> PersonCredential | None:
    """Create the configured owner login when it does not already exist."""
    if not settings.remy_owner_password:
        return None
    username = normalize_username(settings.remy_owner_username)
    password_hash = hash_password(settings.remy_owner_password)
    try:
        result = await session.execute(
            select(Person).where(Person.subject_id == settings.remy_owner_subject_id)
        )
        owner = result.scalar_one_or_none()
        if owner is None or owner.trust_rank != 0 or not owner.is_active:
            raise IdentityUnavailable("The configured owner person is missing or invalid.")
        existing = await session.execute(
            select(PersonCredential).where(PersonCredential.person_id == owner.id)
        )
        if existing.scalar_one_or_none() is not None:
            return None
        collision = await session.execute(
            select(PersonCredential.person_id).where(
                PersonCredential.username == username
            )
        )
        if collision.scalar_one_or_none() is not None:
            raise IdentityUnavailable("The owner username is already in use.")
        now = utc_now()
        credential = PersonCredential(
            person_id=owner.id,
            username=username,
            password_hash=password_hash,
            password_changed_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(credential)
        await session.commit()
        await session.refresh(credential)
        return credential
    except IdentityUnavailable:
        await session.rollback()
        raise
    except InvalidRequest as exc:
        await session.rollback()
        raise IdentityUnavailable(str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise IdentityUnavailable("Owner credential bootstrap conflicted.") from exc
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Owner credential bootstrap failed.") from exc
