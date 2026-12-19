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
import ssl as _ssl
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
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


def _is_private_host(host: str) -> bool:
    """Return True when *host* (a literal IP or hostname) is unsafe to contact.

    A literal IP address is checked directly. A hostname is resolved via DNS and
    every resolved address must be public — if ANY address is private, the host
    is unsafe. Unresolvable hostnames are treated as unsafe (fail closed).
    """
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # A hostname: resolve it. All addresses must be public.
        addresses = _resolve_host_ips(host)
        if not addresses:
            return True
        return any(_is_private_ip(addr) for addr in addresses)
    return _is_private_ip(ip)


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


class _PinnedIPBackend(httpcore.AsyncNetworkBackend):
    """Network backend that connects to a pre-validated IP while preserving the original hostname for TLS.

    DNS is resolved once and every resolved address is validated as public. The backend then
    connects to the first validated IP directly, bypassing httpcore's own DNS resolution. This
    prevents DNS rebinding between validation and connection: the address actually contacted is
    guaranteed to be one that was validated.

    The original hostname is preserved in the URL, so httpcore uses it for:
      - TLS SNI (Server Name Indication)
      - TLS certificate hostname verification
      - HTTP Host header (set by httpx from the URL)

    Certificate chain validation and hostname verification are both fully enabled.
    """

    def __init__(
        self,
        ip: ipaddress._BaseAddress,
        port: int | None,
    ):
        self._ip = ip
        self._port = port
        self._backend = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: httpcore.Timeout,
        **kwargs: Any,
    ) -> httpcore.AsyncByteStream:
        # Ignore DNS resolution of *host*; connect directly to the pre-validated IP.
        # The *host* parameter is still used by httpcore's connect_tls for SNI and
        # certificate hostname verification, so TLS remains fully verified.
        connect_port = self._port or port
        return await self._backend.connect_tcp(
            str(self._ip), connect_port, timeout, **kwargs
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: httpcore.Timeout,
        **kwargs: Any,
    ) -> httpcore.AsyncByteStream:
        return await self._backend.connect_unix_socket(path, timeout, **kwargs)

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class _HttpcoreResponseStream(httpx.AsyncByteStream):
    """Adapter that wraps an httpcore response stream as an HTTPX AsyncByteStream.

    This adapter:
    - Iterates over the underlying httpcore response stream without buffering.
    - Forwards response bytes as they arrive.
    - Closes the underlying stream when HTTPX closes the response (via aclose).
    - Handles cancellation and errors by closing the underlying stream.
    - Avoids connection leaks by ensuring the stream is always closed.
    """

    def __init__(self, httpcore_stream: httpcore.AsyncByteStream) -> None:
        self._stream = httpcore_stream
        self._closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._stream:
                yield chunk
        except BaseException:
            # On any error (including cancellation), ensure the stream is closed.
            await self.aclose()
            raise
        finally:
            # Normal completion - close the underlying stream.
            await self.aclose()

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await self._stream.aclose()


class _PinnedIPTransport(httpx.AsyncBaseTransport):
    """HTTPX transport that connects to a pre-validated IP via httpcore.

    This transport creates an httpcore connection pool with a custom network backend
    that pins the TCP connection to a validated IP address while preserving the
    original hostname for TLS SNI and certificate verification.
    """

    def __init__(
        self,
        ip: ipaddress._BaseAddress,
        port: int | None,
        ssl_context: _ssl.SSLContext,
        retries: int = 0,
    ):
        self._ip = ip
        self._port = port
        self._ssl_context = ssl_context
        self._retries = retries
        # Create the httpcore connection pool with our custom network backend.
        # The pool handles connection reuse, keep-alive, and TLS.
        self._pool = httpcore.AsyncConnectionPool(
            network_backend=_PinnedIPBackend(ip=ip, port=port),
            ssl_context=ssl_context,
            retries=retries,
            # Disable keep-alive for setup requests to ensure fresh connections.
            # This is a one-shot request, so pooling isn't beneficial.
            keepalive_expiry=None,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # Build an httpcore request from the HTTPX request.
        # The URL already contains the original hostname, so httpcore will use it
        # for SNI and certificate verification.
        # Construct full path including query string.
        full_path = request.url.path
        if request.url.query:
            full_path = f"{full_path}?{request.url.query}"
        # Build the URL string for httpcore (preserving original hostname for SNI)
        url_str = f"{request.url.scheme}://{request.url.host}"
        if request.url.port:
            url_str += f":{request.url.port}"
        url_str += full_path
        httpcore_request = httpcore.Request(
            method=request.method,
            url=url_str,
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )

        try:
            httpcore_response = await self._pool.handle_async_request(httpcore_request)
        except httpcore.ConnectError as exc:
            # Map httpcore connection errors to HTTPX transport errors.
            raise httpx.ConnectError(str(exc)) from exc
        except httpcore.ConnectTimeout as exc:
            raise httpx.ConnectTimeout(str(exc)) from exc
        except httpcore.ReadTimeout as exc:
            raise httpx.ReadTimeout(str(exc)) from exc
        except httpcore.WriteTimeout as exc:
            raise httpx.WriteTimeout(str(exc)) from exc
        except httpcore.PoolTimeout as exc:
            raise httpx.PoolTimeout(str(exc)) from exc
        except httpcore.ProtocolError as exc:
            raise httpx.ProtocolError(str(exc)) from exc
        except httpcore.UnsupportedProtocol as exc:
            raise httpx.UnsupportedProtocol(str(exc)) from exc
        except httpcore.TooManyRedirects as exc:
            raise httpx.TooManyRedirects(str(exc)) from exc
        except httpcore.RedirectLoop as exc:
            raise httpx.RedirectLoop(str(exc)) from exc
        except Exception as exc:
            raise httpx.TransportError(str(exc)) from exc

        # Convert httpcore response to HTTPX response with proper streaming.
        # Wrap the httpcore stream in our adapter to ensure correct lifecycle.
        stream = _HttpcoreResponseStream(httpcore_response.stream)
        return httpx.Response(
            status_code=httpcore_response.status,
            headers=httpcore_response.headers,
            stream=stream,
            extensions=httpcore_response.extensions,
            request=request,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


def _models_url(endpoint: str) -> tuple[str, str, int]:
    """Build the /models URL keeping the original hostname.

    Returns (url, host_header_value, port).

    The hostname is preserved in the URL so that httpx sets the correct ``Host``
    header and httpcore uses it for TLS SNI and certificate verification. The
    actual TCP connection is made to the pinned IP by ``_PinnedIPBackend``.
    """
    normalized = endpoint.strip().rstrip("/")
    if not normalized:
        raise HTTPException(status_code=400, detail="A provider endpoint is required to discover models.")
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Provider endpoint must be an http or https URL.")
    # Reject URLs with embedded credentials (user:pass@host)
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=400,
            detail="Provider endpoint must not contain embedded credentials.",
        )

    # Build the full URL with /models path
    url = f"{normalized}/models"

    # Construct the correct Host header value (includes port for non-standard ports)
    # For IPv6 literals, parsed.hostname strips brackets; we need to preserve them for Host header
    hostname = parsed.hostname or ""
    # Check if the original netloc was an IPv6 literal (starts with '[')
    netloc = parsed.netloc
    if netloc.startswith("["):
        # IPv6 literal: extract host with brackets for Host header
        # netloc format: [::1]:port or [::1]
        if "]" in netloc:
            bracket_end = netloc.index("]")
            host_for_header = netloc[:bracket_end + 1]
            # Check for port after ]
            if len(netloc) > bracket_end + 1 and netloc[bracket_end + 1] == ":":
                port = int(netloc[bracket_end + 2:])
            else:
                port = None
        else:
            host_for_header = hostname
            port = parsed.port
    else:
        host_for_header = hostname
        port = parsed.port

    default_port = 443 if parsed.scheme == "https" else 80
    effective_port = port if port is not None else default_port

    if port is not None and port != default_port:
        host_header = f"{host_for_header}:{port}"
    else:
        host_header = host_for_header

    return url, host_header, effective_port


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

    # Build the models URL keeping the original hostname. httpx sets the Host
    # header from the URL, and httpcore uses the hostname for TLS SNI and
    # certificate verification. The TCP connection goes to the pinned IP via
    # _PinnedIPTransport, bypassing DNS resolution after validation.
    models_url, host_header, _ = _models_url(endpoint)
    headers = {"Accept": "application/json", "Host": host_header}
    if payload.provider_api_key.strip():
        headers["Authorization"] = f"Bearer {payload.provider_api_key.strip()}"
    ssl_context = _ssl.create_default_context()
    # Full certificate chain validation AND hostname verification. The hostname
    # in the URL matches the certificate the server presents for that hostname;
    # we connect to the IP at the TCP layer, but TLS authenticates the hostname.
    transport = _PinnedIPTransport(
        ip=pinned_ip,
        port=parsed.port,
        ssl_context=ssl_context,
        retries=0,
    )
    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            response = await client.get(models_url, headers=headers)
        response.raise_for_status()
        body = response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="The provider model list could not be loaded.") from exc
    finally:
        await transport.aclose()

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

    # Atomic single-use setup: claim the setup transition with an atomic
    # conditional UPDATE. Exactly one request can flip setup_completed from
    # false to true; all others see rowcount 0 and are rejected. This works
    # identically on SQLite and PostgreSQL because the UPDATE acquires a lock
    # on the singleton row and the WHERE clause is evaluated atomically.
    # All changes (setup-state claim + owner creation + credential) commit
    # together in one transaction; any failure rolls back the claim.
    try:
        # Ensure the singleton row exists (idempotent).
        # Use SQLite-compatible INSERT OR IGNORE; works on both SQLite and PostgreSQL
        # when using the appropriate dialect-specific syntax.
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        if session.bind.dialect.name == "sqlite":
            await session.execute(
                sqlite_insert(SetupState).values(id="single", setup_completed=False).prefix_with("OR IGNORE")
            )
        else:
            await session.execute(
                pg_insert(SetupState).values(id="single", setup_completed=False).on_conflict_do_nothing(
                    index_elements=["id"]
                )
            )
        await session.flush()

        # Atomically claim the setup transition. Only one request can observe
        # setup_completed = false and flip it to true.
        result = await session.execute(
            update(SetupState)
            .where(SetupState.id == "single")
            .where(SetupState.setup_completed.is_(False))
            .values(setup_completed=True, setup_completed_at=utc_now())
        )
        if result.rowcount == 0:
            # Another request already claimed the setup transition.
            await session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Setup is already complete.",
            )
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Setup storage is unavailable.") from exc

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
