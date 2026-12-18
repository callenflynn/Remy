"""Setup wizard endpoints: model discovery and first-run owner bootstrapping.

Setup can only be completed once. When network exposure is enabled, a one-time
setup token is required and failed token verification is rate-limited. The
bootstrap token is invalidated after successful setup so it cannot be reused.
Setup tokens are never echoed in logs or API responses.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import ssl
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import insert, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import auth as auth_service
from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.errors import InvalidRequest
from src.api.models import Person, PersonCredential, SetupState, utc_now
from src.api.routes.status import build_me
from src.api.schemas import MeOut, SetupModelsOut, SetupModelsRequest, SetupRequest, SetupStatusOut
from src.api.security import (
    IdentityUnavailable,
    _compare,
)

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


def _is_private_ip(ip: ipaddress._BaseAddress) -> bool:
    """Return True when *ip* is private, loopback, link-local, or otherwise unsafe.

    Handles IPv4-mapped IPv6 addresses (``::ffff:IPv4``) by checking the
    embedded IPv4 address. Unspecified addresses (``0.0.0.0``, ``::``) are
    treated as unsafe.
    """
    # Unspecified address is not a valid destination.
    if ip.is_unspecified:
        return True
    if ip.is_private or ip.is_loopback or ip.is_link_local:
        return True
    # IPv4-mapped IPv6: ::ffff:IPv4 — check the embedded IPv4 address.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_private_ip(ip.ipv4_mapped)
    return False


def _resolve_host_ips(host: str) -> list[ipaddress._BaseAddress]:
    """Resolve *host* to all IP addresses, handling IPv4 and IPv6.

    Returns an empty list when DNS resolution fails. Multiple DNS records are
    all returned so callers can check every address, not just the first.
    """
    try:
        infos = socket.getaddrinfo(
            host, None, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
    except OSError:
        return []
    ips: list[ipaddress._BaseAddress] = []
    for info in infos:
        addr = info[4][0]
        try:
            ips.append(ipaddress.ip_address(addr))
        except ValueError:
            continue
    return ips


def _format_host_for_url(ip: ipaddress._BaseAddress) -> str:
    """Format an IP address for use in a URL host position.

    IPv6 addresses are bracketed (``[::1]``) as required by RFC 3986.
    """
    if isinstance(ip, ipaddress.IPv6Address):
        return f"[{ip}]"
    return str(ip)


class _PinnedIPTransport(httpx.AsyncBaseTransport):
    """HTTP transport that connects to a pre-validated IP while preserving the original Host header.

    DNS is resolved once and every resolved address is validated as public. The transport then
    connects to the first validated IP directly, bypassing httpx's own DNS resolution. This
    prevents DNS rebinding between validation and connection: the address actually contacted is
    guaranteed to be one that was validated.

    The original hostname is preserved in the ``Host`` header so virtual hosting works correctly.
    TLS certificate chain validation is performed against the system CA bundle, but hostname
    matching is skipped because we connect to an IP address rather than the hostname (SNI would
    otherwise be the IP, which most provider certificates do not cover).
    """

    def __init__(
        self,
        ip: ipaddress._BaseAddress,
        port: int | None,
        is_https: bool,
        original_host: str,
    ):
        self._ip = ip
        self._port = port or (443 if is_https else 80)
        self._is_https = is_https
        self._original_host = original_host
        # Validate the cert chain but skip hostname matching: we connect to an IP, so SNI
        # would be the IP and most provider certificates do not include IP SANs.
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_REQUIRED
        self._inner = httpx.AsyncHTTPTransport(retries=0, verify=ssl_context)

    async def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Rewrite the URL to connect to the pinned IP, preserving Host and path/query."""
        host = _format_host_for_url(self._ip)
        url = request.url.copy_with(host=host)
        headers = dict(request.headers)
        headers["Host"] = self._original_host
        pinned_request = httpx.Request(
            method=request.method,
            url=url,
            headers=headers,
            content=request.content,
        )
        return await self._inner.handle_request(pinned_request)


def _models_url_with_ip(endpoint: str, pinned_ip: ipaddress._BaseAddress) -> str:
    """Build the /models URL with the host replaced by a pinned IP address.

    The pinned IP is the address that was validated as public; connecting to it
    directly (rather than re-resolving DNS) prevents DNS rebinding.
    """
    normalized = endpoint.strip().rstrip("/")
    if not normalized:
        raise HTTPException(status_code=400, detail="A provider endpoint is required to discover models.")
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Provider endpoint must be an http or https URL.")
    host_str = _format_host_for_url(pinned_ip)
    netloc = f"{host_str}:{parsed.port}" if parsed.port else host_str
    return f"{parsed.scheme}://{netloc}/models"


router = APIRouter(prefix="/v1/setup", tags=["setup"])

# Setup token rate limiting: in-memory counter keyed by client IP.
# Setup only happens once, so an in-memory limiter is sufficient — it resets
# after successful setup invalidates the token. Failed attempts are bounded to
# prevent brute-forcing the one-time bootstrap token.
_SETUP_TOKEN_ATTEMPTS: dict[str, list[float]] = defaultdict(list)
_SETUP_TOKEN_LOCK = threading.Lock()
_SETUP_TOKEN_MAX_ATTEMPTS = 10
_SETUP_TOKEN_WINDOW_SECONDS = 15 * 60  # 15 minutes


def _check_setup_token_rate_limit(client_ip: str | None) -> None:
    """Raise HTTP 429 when *client_ip* has too many failed setup token attempts."""
    if client_ip is None:
        client_ip = "unknown"
    now = time.monotonic()
    with _SETUP_TOKEN_LOCK:
        window_start = now - _SETUP_TOKEN_WINDOW_SECONDS
        attempts = [
            t for t in _SETUP_TOKEN_ATTEMPTS[client_ip] if t > window_start
        ]
        if len(attempts) >= _SETUP_TOKEN_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many setup token attempts. Try again later.",
            )
        _SETUP_TOKEN_ATTEMPTS[client_ip] = attempts


def _record_setup_token_failure(client_ip: str | None) -> None:
    """Record a failed setup token attempt for rate limiting."""
    if client_ip is None:
        client_ip = "unknown"
    with _SETUP_TOKEN_LOCK:
        _SETUP_TOKEN_ATTEMPTS[client_ip].append(time.monotonic())


def _clear_setup_token_rate_limit(client_ip: str | None) -> None:
    """Clear setup token rate-limit state after successful setup."""
    if client_ip is None:
        client_ip = "unknown"
    with _SETUP_TOKEN_LOCK:
        _SETUP_TOKEN_ATTEMPTS.pop(client_ip, None)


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
    # Reject URLs with embedded credentials (user:pass@host) which could be
    # used to exfiltrate data or bypass network controls.
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=400,
            detail="Provider endpoint must not contain embedded credentials.",
        )
    # Resolve all DNS addresses for the host.
    addresses = _resolve_host_ips(host)
    if not addresses:
        # Try as a literal IP address.
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="Unable to resolve provider endpoint hostname.",
            )

    # Separate public and private addresses.
    private_addresses = [addr for addr in addresses if _is_private_ip(addr)]
    public_addresses = [addr for addr in addresses if not _is_private_ip(addr)]

    if private_addresses and not public_addresses:
        # All addresses are private/local — only allowed via DIRECT_BASE_URL.
        if not settings.direct_base_url or endpoint.strip().rstrip("/") != settings.direct_base_url.strip().rstrip("/"):
            raise HTTPException(
                status_code=400,
                detail="Provider model discovery is not allowed for private or local endpoints.",
            )
        # Use the first address (may be private) for DIRECT_BASE_URL.
        pinned_ip = addresses[0]
    elif private_addresses:
        # Mixed public and private — DNS rebinding risk; refuse to connect.
        raise HTTPException(
            status_code=400,
            detail="Provider endpoint resolves to both public and private addresses — refusing to connect.",
        )
    else:
        # All addresses are public — prefer IPv4, fall back to IPv6.
        ipv4_addresses = [addr for addr in public_addresses if isinstance(addr, ipaddress.IPv4Address)]
        pinned_ip = ipv4_addresses[0] if ipv4_addresses else public_addresses[0]

    # Build the models URL with the pinned IP and connect directly to it,
    # bypassing httpx's own DNS resolution to prevent DNS rebinding.
    models_url = _models_url_with_ip(endpoint, pinned_ip)
    headers = {"Accept": "application/json", "Host": host}
    if payload.provider_api_key.strip():
        headers["Authorization"] = f"Bearer {payload.provider_api_key.strip()}"
    transport = _PinnedIPTransport(
        ip=pinned_ip,
        port=parsed.port,
        is_https=parsed.scheme == "https",
        original_host=host,
    )
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, transport=transport) as client:
            response = await client.get(models_url, headers=headers)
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
    # user cannot claim the owner account during first-run setup. Token
    # verification is rate-limited per client IP to prevent brute-forcing.
    client_ip = request.client.host if request.client is not None else None
    if settings.remy_network_exposure:
        _check_setup_token_rate_limit(client_ip)
        provided_token = request.headers.get("X-Setup-Token")
        if not provided_token or not _compare(provided_token, settings.remy_setup_token or ""):
            _record_setup_token_failure(client_ip)
            # Generic message: does not reveal whether the token was missing or wrong.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Setup authentication failed.",
            )
        _clear_setup_token_rate_limit(client_ip)

    # Atomic single-use setup: lock the singleton setup_state row so two
    # concurrent requests cannot both pass the "already complete" check and
    # create credentials. The row always exists (created by migration), so the
    # lock works even before the owner Person row is created.
    try:
        # Ensure the singleton row exists, then lock it.
        await session.execute(
            insert(SetupState).values(id="single", setup_completed=False).on_conflict_do_nothing(
                index_elements=["id"]
            )
        )
        await session.flush()
        result = await session.execute(
            select(SetupState).where(SetupState.id == "single").with_for_update(nowait=True)
        )
        setup_state = result.scalar_one()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Setup storage is unavailable.") from exc

    if setup_state.setup_completed:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Setup is already complete.")

    owner = await _owner(session, settings)
    if owner is None or owner.trust_rank != 0 or not owner.is_active:
        await session.rollback()
        raise IdentityUnavailable("The configured owner person is missing or invalid.")

    existing = (
        await session.execute(
            select(PersonCredential).where(
                PersonCredential.person_id == owner.id
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Setup is already complete.")

    try:
        credential = await auth_service.set_credential(
            session, owner, username=payload.username, password=payload.password
        )
        # Mark setup as completed atomically with the credential creation.
        setup_state.setup_completed = True
        setup_state.setup_completed_at = utc_now()
        await session.commit()
    except (InvalidRequest, HTTPException):
        await session.rollback()
        raise
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Setup storage is unavailable.") from exc

    # Invalidate the bootstrap token after successful setup so it cannot be
    # reused. Write updated .env without the token and clear the settings cache.
    if settings.remy_network_exposure:
        _write_local_settings({"REMY_SETUP_TOKEN": ""})
        os.environ.pop("REMY_SETUP_TOKEN", None)
        get_settings.cache_clear()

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
