import pytest
from fastapi import HTTPException

from src.api.config import Settings
from src.api.security import (
    AccessDenied,
    Capability,
    IdentityUnavailable,
    TrustRank,
    authenticate_bearer,
    require_capability,
)


def settings(**overrides: str) -> Settings:
    values = {
        "remy_owner_token": "owner-secret",
        "remy_public_token": "public-secret",
        "remy_trusted_tokens_json": (
            '[{"token":"friend-secret","subject_id":"person-friend",'
            '"capabilities":["calendar"]}]'
        ),
    }
    values.update(overrides)
    return Settings(**values)


def test_missing_owner_configuration_fails_closed() -> None:
    with pytest.raises(IdentityUnavailable):
        authenticate_bearer("Bearer public-secret", Settings(remy_public_token="public-secret"))


def test_owner_is_the_only_rank_zero_principal() -> None:
    principal = authenticate_bearer("Bearer owner-secret", settings())
    assert principal.subject_id == "owner"
    assert principal.rank is TrustRank.OWNER
    assert principal.can(Capability.TERMINAL)


def test_rank_one_requires_explicit_capability() -> None:
    principal = authenticate_bearer("Bearer friend-secret", settings())
    assert principal.rank is TrustRank.TRUSTED
    require_capability(principal, Capability.CALENDAR)
    with pytest.raises(AccessDenied):
        require_capability(principal, Capability.MEMORY_READ)


def test_rank_two_is_public_chat_only() -> None:
    principal = authenticate_bearer("Bearer public-secret", settings())
    assert principal.rank is TrustRank.PUBLIC
    require_capability(principal, Capability.CHAT)
    with pytest.raises(AccessDenied):
        require_capability(principal, Capability.MEMORY_READ)
    with pytest.raises(AccessDenied):
        require_capability(principal, Capability.CODE)


def test_claimed_identity_header_is_not_an_authentication_path() -> None:
    with pytest.raises(HTTPException) as error:
        authenticate_bearer("Bearer claimed-user", settings())
    assert error.value.status_code == 401
