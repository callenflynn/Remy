"""Authenticated identity and fail-closed trust-rank enforcement for Remy.

The model must never choose an identity. This module accepts only bearer credentials
configured by the application owner and treats missing identity configuration as an
availability failure rather than anonymous access.
"""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from fastapi import Header, HTTPException, status

from src.api.config import Settings, get_settings


class TrustRank(IntEnum):
    OWNER = 0
    TRUSTED = 1
    PUBLIC = 2


class Capability(str):
    CHAT = "chat"
    MEMORY_READ = "memory:read"
    MEMORY_WRITE = "memory:write"
    TOOLS = "tools"
    TERMINAL = "terminal"
    FILES = "files"
    CALENDAR = "calendar"
    CODE = "code"
    EXTERNAL_MESSAGE = "external_message"


@dataclass(frozen=True)
class Principal:
    subject_id: str
    rank: TrustRank
    capabilities: frozenset[str]
    auth_source: str = "bearer"

    def can(self, capability: str) -> bool:
        return self.rank == TrustRank.OWNER or capability in self.capabilities


class IdentityUnavailable(RuntimeError):
    """Raised when identity cannot be established safely."""


class AccessDenied(PermissionError):
    """Raised when an authenticated principal lacks a capability."""


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=message,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _service_unavailable(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=message)


def _compare(provided: str, expected: str | None) -> bool:
    return bool(expected) and hmac.compare_digest(provided.encode(), expected.encode())


def _trusted_entries(settings: Settings) -> list[tuple[str, Principal]]:
    try:
        raw: Any = json.loads(settings.remy_trusted_tokens_json or "[]")
    except json.JSONDecodeError as exc:
        raise IdentityUnavailable("Trusted-token configuration is invalid.") from exc
    if not isinstance(raw, list):
        raise IdentityUnavailable("Trusted-token configuration must be a list.")

    principals: list[tuple[str, Principal]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise IdentityUnavailable("Trusted-token entries must be objects.")
        token = entry.get("token")
        subject_id = entry.get("subject_id")
        capabilities = entry.get("capabilities", [])
        if not isinstance(token, str) or not token:
            raise IdentityUnavailable("Every trusted principal needs a token.")
        if not isinstance(subject_id, str) or not subject_id:
            raise IdentityUnavailable("Every trusted principal needs a subject_id.")
        if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
            raise IdentityUnavailable("Trusted capabilities must be a list of strings.")
        principals.append((
            token,
            Principal(
                subject_id=subject_id,
                rank=TrustRank.TRUSTED,
                capabilities=frozenset(capabilities),
                auth_source="configured_trusted_token",
            ),
        ))
    return principals


def authenticate_bearer(authorization: str | None, settings: Settings) -> Principal:
    """Resolve an authenticated principal, never accepting a claimed identity.

    The owner credential is singular by construction: one configured setting maps to
    one owner subject. Rank-1 credentials carry explicit capabilities. Rank 2 is a
    separately configured public credential with only public conversation capability.
    """
    if not settings.remy_owner_token:
        raise IdentityUnavailable("Owner authentication is not configured.")
    if not authorization or not authorization.startswith("Bearer "):
        raise _unauthorized("A bearer credential is required.")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise _unauthorized("A bearer credential is required.")

    if _compare(token, settings.remy_owner_token):
        return Principal(
            subject_id=settings.remy_owner_subject_id,
            rank=TrustRank.OWNER,
            capabilities=frozenset(),
            auth_source="configured_owner_token",
        )

    for configured, principal in _trusted_entries(settings):
        if _compare(token, configured):
            return principal

    if _compare(token, settings.remy_public_token):
        return Principal(
            subject_id="public",
            rank=TrustRank.PUBLIC,
            capabilities=frozenset({Capability.CHAT}),
            auth_source="configured_public_token",
        )
    raise _unauthorized("The bearer credential is not recognized.")


def require_capability(principal: Principal, capability: str) -> None:
    if not principal.can(capability):
        raise AccessDenied(f"The authenticated principal is not authorized for {capability}.")


def authenticated_principal(
    authorization: str | None = Header(default=None),
) -> Principal:
    """FastAPI dependency using only deployment-controlled settings."""
    try:
        return authenticate_bearer(authorization, get_settings())
    except IdentityUnavailable as exc:
        raise _service_unavailable(str(exc)) from exc


def require_public_chat(principal: Principal) -> Principal:
    try:
        require_capability(principal, Capability.CHAT)
    except AccessDenied as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return principal
