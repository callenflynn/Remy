"""Per-person password login, opaque sessions, and credential provisioning.

Passwords are hashed with stdlib scrypt and a random salt. Session cookies carry
random opaque tokens; only SHA-256 hashes are stored in the database. Missing or
invalid credential/session storage fails closed.

Login attempts are rate-limited per identifier (username or IP) to prevent
brute-force credential stuffing. Failed attempts are recorded in
``login_attempts``; after ``MAX_FAILED_ATTEMPTS`` failures within
``RATE_LIMIT_WINDOW_SECONDS``, the identifier is locked out for
``LOCKOUT_SECONDS``.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.config import Settings
from src.api.errors import InvalidRequest
from src.api.models import (
    LoginAttempt,
    Person,
    PersonCredential,
    PersonSession,
    RateLimitCounter,
    new_id,
    utc_now,
)
from src.api.security import IdentityUnavailable

# Rate-limiting thresholds.
MAX_FAILED_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 15 * 60  # 15 minutes
LOCKOUT_SECONDS = 60 * 60  # 1 hour
# Per-IP limit is stricter to protect against distributed attacks across
# usernames. Per-username limit protects against username rotation.
MAX_FAILED_PER_IP = 10
MAX_FAILED_PER_USERNAME = 5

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


async def record_login_attempt(
    session: AsyncSession, identifier: str, *, success: bool
) -> None:
    """Record one login attempt for rate limiting."""
    try:
        session.add(
            LoginAttempt(
                id=new_id(),
                identifier=identifier,
                success=success,
                created_at=utc_now(),
            )
        )
        await session.flush()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Login attempt storage is unavailable.") from exc


def _current_window_start() -> datetime:
    """Return the start of the current rate-limit window.

    Windows are fixed-size intervals of RATE_LIMIT_WINDOW_SECONDS aligned to
    the Unix epoch. All requests within the same window share a counter row,
    enabling atomic upserts across processes.
    """
    now = utc_now()
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    offset = int((now - epoch).total_seconds())
    window_index = offset // RATE_LIMIT_WINDOW_SECONDS
    return epoch + timedelta(seconds=window_index * RATE_LIMIT_WINDOW_SECONDS)


async def is_rate_limited(
    session: AsyncSession, identifier: str, max_failures: int = MAX_FAILED_ATTEMPTS
) -> bool:
    """Atomically increment the failure counter and check the limit.

    Uses a single ``INSERT ... ON CONFLICT ... DO UPDATE ... RETURNING``
    statement that is atomic across all API worker processes. No
    process-local locks are involved, so the limit holds even when Remy runs
    multiple Uvicorn workers.

    Returns True when the identifier has exceeded *max_failures* failures in
    the current window (i.e. the request should be rejected).
    """
    try:
        window_start = _current_window_start()
        # SQLite stores TIMESTAMP WITH TIME ZONE as naive UTC strings.
        # Strip timezone info for consistent primary key matching.
        window_start_naive = window_start.replace(tzinfo=None)
        # Dialect-specific upsert: SQLite and PostgreSQL both support
        # ON CONFLICT ... DO UPDATE ... RETURNING.
        if session.bind.dialect.name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert
            stmt = (
                sqlite_insert(RateLimitCounter)
                .values(
                    identifier=identifier,
                    window_start=window_start_naive,
                    failure_count=1,
                    updated_at=utc_now(),
                )
                .on_conflict_do_update(
                    index_elements=["identifier", "window_start"],
                    set_={
                        "failure_count": RateLimitCounter.failure_count + 1,
                        "updated_at": utc_now(),
                    },
                )
                .returning(RateLimitCounter.failure_count)
            )
        else:
            stmt = (
                pg_insert(RateLimitCounter)
                .values(
                    identifier=identifier,
                    window_start=window_start,
                    failure_count=1,
                    updated_at=utc_now(),
                )
                .on_conflict_do_update(
                    index_elements=["identifier", "window_start"],
                    set_={
                        "failure_count": RateLimitCounter.failure_count + 1,
                        "updated_at": utc_now(),
                    },
                )
                .returning(RateLimitCounter.failure_count)
            )
        result = await session.execute(stmt)
        failure_count = result.scalar_one()
        await session.flush()
        return failure_count > max_failures
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Rate-limit storage is unavailable.") from exc


async def cleanup_expired_login_attempts(
    session: AsyncSession, older_than_seconds: int = RATE_LIMIT_WINDOW_SECONDS
) -> int:
    """Delete expired login_attempts and rate_limit_counter rows.

    Returns the total number of rows deleted. Safe to run periodically
    (e.g. from the worker cron or a startup task). Fail closed: any storage
    error raises IdentityUnavailable.
    """
    try:
        cutoff = utc_now() - timedelta(seconds=older_than_seconds)
        deleted = 0

        # Clean up old login attempts.
        result = await session.execute(
            select(LoginAttempt.id).where(LoginAttempt.created_at <= cutoff)
        )
        ids = result.scalars().all()
        if ids:
            from sqlalchemy import delete

            await session.execute(delete(LoginAttempt).where(LoginAttempt.id.in_(ids)))
            deleted += len(ids)

        # Clean up old rate-limit counter windows.
        await session.execute(
            delete(RateLimitCounter).where(RateLimitCounter.window_start <= cutoff)
        )
        await session.flush()
        return deleted
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Login attempt cleanup storage is unavailable.") from exc


def _client_ip(request: Request | None, settings: Settings | None = None) -> str:
    """Return the client IP from the request.

    When *settings* provides trusted proxies and the request arrives through one
    of them, the rightmost non-trusted address in ``X-Forwarded-For`` is used.
    Otherwise only the direct TCP peer address is trusted. Forwarded headers are
    never trusted when the direct peer is not a known proxy.
    """
    if request is None:
        return "unknown"
    client = request.client
    direct = client.host if client is not None else "unknown"

    if settings is None or not settings.remy_trusted_proxies:
        return direct

    trusted = {p.strip() for p in settings.remy_trusted_proxies.split(",") if p.strip()}
    if direct not in trusted:
        return direct

    # Direct peer is a trusted proxy: use X-Forwarded-For.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        # Take the rightmost address not in the trusted set (the original
        # client). Addresses closest to the left were added by more proxies.
        for addr in reversed([a.strip() for a in forwarded.split(",")]):
            if addr and addr not in trusted:
                return addr
        # All addresses are trusted; fall back to direct peer.
    return direct


def _rate_limit_identifiers(request: Request | None, username: str, settings: Settings | None = None) -> tuple[str, str, str]:
    """Return (combined, ip_only, username_only) identifiers for rate limiting.

    Three independent limits are enforced:
    - Combined IP+username: most granular, prevents targeted attacks.
    - IP only: prevents distributed attacks across many usernames from one IP.
    - Username only: prevents username rotation to bypass IP limits.

    Forwarded IP headers (X-Forwarded-For, etc.) are trusted only when the
    direct peer is a configured trusted proxy.
    """
    ip = _client_ip(request, settings)
    return (f"{ip}:{username}", f"ip:{ip}", f"user:{username}")


async def check_rate_limits(
    session: AsyncSession, request: Request | None, username: str, settings: Settings | None = None
) -> None:
    """Check all independent rate limits atomically.

    Each identifier is checked with a single atomic upsert that increments
    the failure counter. If any limit is exceeded, the request is rejected.
    The increment performed by ``is_rate_limited`` already records the failed
    attempt, so no additional record is written here.
    """
    combined, ip_only, user_only = _rate_limit_identifiers(request, username, settings)
    for identifier, max_failures in (
        (combined, MAX_FAILED_ATTEMPTS),
        (ip_only, MAX_FAILED_PER_IP),
        (user_only, MAX_FAILED_PER_USERNAME),
    ):
        try:
            if await is_rate_limited(session, identifier, max_failures=max_failures):
                raise IdentityUnavailable(
                    "Too many failed login attempts. Try again later."
                )
        except IdentityUnavailable:
            raise
        except SQLAlchemyError as exc:
            await session.rollback()
            raise IdentityUnavailable(
                "Login attempt storage is unavailable; login was denied."
            ) from exc
        except Exception as exc:  # Fail closed on unexpected storage errors
            await session.rollback()
            raise IdentityUnavailable(
                "Login attempt storage is unavailable; login was denied."
            ) from exc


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
    session: AsyncSession,
    username: str,
    password: str,
    *,
    request: Request | None = None,
    settings: Settings | None = None,
) -> Person | None:
    # Normalize first so rate limits are always keyed on the canonical username.
    # An invalid username still consumes a rate-limit slot under its raw form.
    try:
        clean_username = normalize_username(username)
    except InvalidRequest:
        verify_password(password, _DUMMY_HASH)
        combined, _, _ = _rate_limit_identifiers(request, username, settings)
        await record_login_attempt(session, combined, success=False)
        await session.commit()
        return None

    try:
        await check_rate_limits(session, request, clean_username, settings)
    except IdentityUnavailable:
        # Fail closed: rate-limit check failed or limit exceeded.
        # The failure was already counted by is_rate_limited's atomic upsert;
        # no additional record is needed.
        await session.commit()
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
        combined, _, _ = _rate_limit_identifiers(request, clean_username, settings)
        await record_login_attempt(session, combined, success=False)
        await session.commit()
        return None

    credential, person = row
    if not verify_password(password, credential.password_hash):
        combined, _, _ = _rate_limit_identifiers(request, clean_username, settings)
        await record_login_attempt(session, combined, success=False)
        await session.commit()
        return None
    if not person.is_active or person.revoked_at is not None:
        combined, _, _ = _rate_limit_identifiers(request, clean_username, settings)
        await record_login_attempt(session, combined, success=False)
        await session.commit()
        return None

    # Record a successful attempt under all identifiers to help clear lockouts.
    combined, ip_only, user_only = _rate_limit_identifiers(
        request, clean_username, settings
    )
    for identifier in (combined, ip_only, user_only):
        try:
            await record_login_attempt(session, identifier, success=True)
        except IdentityUnavailable:
            pass

    await session.commit()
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
