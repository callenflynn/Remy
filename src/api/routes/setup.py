from __future__ import annotations

import ipaddress
import os
import socket
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import auth as auth_service
from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.errors import InvalidRequest
from src.api.models import Person, PersonCredential
from src.api.routes.status import build_me
from src.api.schemas import MeOut, SetupModelsOut, SetupModelsRequest, SetupRequest, SetupStatusOut
from src.api.security import IdentityUnavailable, bootstrap_people, _compare

# Private/local IP ranges that provider discovery must not reach unless the
# owner has explicitly configured a custom local endpoint.
_PRIVATE_NETWORKS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]


def _is_private_host(host: str) -> bool:
    """Return True when *host* resolves to a private or loopback address."""
    try:
        info = ipaddress.ip_address(host)
    except ValueError:
        try:
            addresses = [a[4][0] for a in socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)]
        except OSError:
            return True
        return any(_is_private_host(addr) for addr in addresses)
    return any(info in net for net in _PRIVATE_NETWORKS)

router = APIRouter(prefix="/v1/setup", tags=["setup"])


def _models_url(base_url: str) -> str:
    normalized = base_url.strip().rstrip("/")
    if not normalized:
        raise HTTPException(status_code=400, detail="A provider endpoint is required to discover models.")
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Provider endpoint must be an http or https URL.")
    return f"{normalized}/models"


def _dotenv_value(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _write_local_settings(values: dict[str, str]) -> None:
    """Update only setup-owned values in .env, preserving unrelated local settings."""
    path = Path(".env")
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    keys = set(values)
    output: list[str] = []
    written: set[str] = set()
    for line in existing:
        name = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if name in keys:
            if name not in written:
                output.append(f"{name}={_dotenv_value(values[name])}")
                written.add(name)
            continue
        output.append(line)
    for name, value in values.items():
        if name not in written:
            output.append(f"{name}={_dotenv_value(value)}")
    content = "\n".join(output).rstrip() + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".env.", dir=str(path.parent), text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


async def _owner(session: AsyncSession, settings: Settings) -> Person | None:
    result = await session.execute(
        select(Person).where(Person.subject_id == settings.remy_owner_subject_id)
    )
    return result.scalar_one_or_none()


@router.get("/status", response_model=SetupStatusOut)
async def setup_status(
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> SetupStatusOut:
    try:
        owner = await _owner(session, settings)
        credential_exists = False
        if owner is not None:
            credential_exists = (
                await session.execute(
                    select(PersonCredential).where(
                        PersonCredential.person_id == owner.id
                    )
                )
            ).scalar_one_or_none() is not None
    except SQLAlchemyError as exc:
        raise IdentityUnavailable("Setup storage is unavailable.") from exc
    return SetupStatusOut(
        setup_required=not credential_exists,
        agent_name=settings.remy_agent_name,
        provider_configured=bool(settings.provider_api_key and settings.provider_model),
    )


@router.post("/models", response_model=SetupModelsOut)
async def discover_models(
    payload: SetupModelsRequest,
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> SetupModelsOut:
    endpoint = payload.provider_base_url.strip() or settings.provider_base_url
    parsed = urlparse(endpoint)
    host = parsed.hostname or ""
    if _is_private_host(host):
        # Private/local endpoints are only reachable through an explicitly
        # configured DIRECT_BASE_URL. Discovery through setup must not be used
        # to probe the local network.
        if not settings.direct_base_url or endpoint.strip().rstrip("/") != settings.direct_base_url.strip().rstrip("/"):
            raise HTTPException(
                status_code=400,
                detail="Provider model discovery is not allowed for private or local endpoints.",
            )
    headers = {"Accept": "application/json"}
    if payload.provider_api_key.strip():
        headers["Authorization"] = f"Bearer {payload.provider_api_key.strip()}"
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            response = await client.get(_models_url(endpoint), headers=headers)
        response.raise_for_status()
        body = response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="The provider model list could not be loaded.") from exc

    raw_models = body.get("data", []) if isinstance(body, dict) else []
    models = sorted(
        {
            item["id"].strip()
            for item in raw_models
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
        }
    )
    return SetupModelsOut(models=models)


@router.post("/complete", response_model=MeOut)
async def complete_setup(
    payload: SetupRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> MeOut:
    # Network exposure requires a one-time setup token so an arbitrary network
    # user cannot claim the owner account during first-run setup.
    if settings.remy_network_exposure:
        provided_token = request.headers.get("X-Setup-Token")
        if not provided_token or not _compare(provided_token, settings.remy_setup_token or ""):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="A valid setup token is required for network-exposed setup.",
            )
    try:
        await bootstrap_people(session, settings)
        owner = await _owner(session, settings)
        if owner is None or owner.trust_rank != 0 or not owner.is_active:
            raise IdentityUnavailable("The configured owner person is missing or invalid.")
        existing = (
            await session.execute(
                select(PersonCredential).where(
                    PersonCredential.person_id == owner.id
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Setup is already complete.")
        credential = await auth_service.set_credential(
            session, owner, username=payload.username, password=payload.password
        )
        await session.commit()
    except (InvalidRequest, HTTPException):
        await session.rollback()
        raise
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Setup storage is unavailable.") from exc

    settings_values = {
        "REMY_OWNER_USERNAME": credential.username,
        "REMY_AGENT_NAME": payload.agent_name.strip(),
        "PROVIDER_API_KEY": payload.provider_api_key.strip(),
        "PROVIDER_MODEL": payload.provider_model.strip(),
        "DIRECT_BASE_URL": payload.provider_base_url.strip(),
    }
    _write_local_settings(settings_values)
    # run.sh exports the initial .env before starting the API. Update the
    # process environment too so the first configured session sees new values
    # without requiring a restart.
    os.environ.update(settings_values)
    get_settings.cache_clear()
    active_settings = get_settings()
    token, _ = await auth_service.create_session(session, owner, active_settings)
    await session.commit()
    response.set_cookie(
        key=active_settings.remy_session_cookie_name,
        value=token,
        max_age=active_settings.remy_session_ttl_seconds,
        httponly=True,
        secure=active_settings.remy_cookie_secure,
        samesite="lax",
        path="/",
    )
    from src.api.security import principal_for_person

    principal = await principal_for_person(session, owner, auth_source="setup")
    return build_me(principal, active_settings)
