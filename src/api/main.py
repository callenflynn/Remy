from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from src.api.artifacts import ArtifactNotFound, ArtifactUnavailable
from src.api.audit import AuditUnavailable
from src.api.config import get_settings
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.policy import PolicyDenied, PolicyUnavailable
from src.api.routes import (
    admin,
    approvals,
    artifacts,
    auth,
    chat,
    cron,
    health,
    memory,
    memory_agent,
    setup,
    status,
)
from src.api.security import IdentityRejected, IdentityUnavailable
from src.memory.service import MemoryNotFound, MemoryUnavailable

settings = get_settings()
app = FastAPI(title="Remy API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["*"],
)

# TrustedHostMiddleware restricts the Host header to prevent DNS rebinding and
# host-header attacks. Allowed hosts are configured explicitly via
# REMY_ALLOWED_HOSTS; loopback is always allowed. Network binding
# (REMY_API_HOST) and allowed HTTP hostnames (REMY_ALLOWED_HOSTS) are separate
# settings — enabling network exposure does NOT silently accept every Host
# header.
_trusted_hosts = {"localhost", "127.0.0.1", settings.remy_api_host}
if settings.remy_network_exposure and settings.remy_allowed_hosts:
    _trusted_hosts |= {
        h.strip() for h in settings.remy_allowed_hosts.split(",") if h.strip()
    }
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=sorted(_trusted_hosts),
)


@app.exception_handler(PolicyDenied)
async def policy_denied_handler(request: Request, exc: PolicyDenied) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(PolicyUnavailable)
async def policy_unavailable_handler(request: Request, exc: PolicyUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(IdentityUnavailable)
async def identity_unavailable_handler(
    request: Request, exc: IdentityUnavailable
) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(IdentityRejected)
async def identity_rejected_handler(
    request: Request, exc: IdentityRejected
) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(MemoryUnavailable)
async def memory_unavailable_handler(request: Request, exc: MemoryUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(AuditUnavailable)
async def audit_unavailable_handler(request: Request, exc: AuditUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(ArtifactUnavailable)
async def artifact_unavailable_handler(
    request: Request, exc: ArtifactUnavailable
) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(ArtifactNotFound)
async def artifact_not_found_handler(
    request: Request, exc: ArtifactNotFound
) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(MemoryNotFound)
async def memory_not_found_handler(
    request: Request, exc: MemoryNotFound
) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(ResourceNotFound)
async def not_found_handler(request: Request, exc: ResourceNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(InvalidRequest)
async def invalid_request_handler(request: Request, exc: InvalidRequest) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": "An internal error occurred."})


app.include_router(health.router)
app.include_router(chat.router)
app.include_router(memory.router)
app.include_router(memory_agent.router)
app.include_router(artifacts.router)
app.include_router(status.router)
app.include_router(approvals.router)
app.include_router(admin.router)
app.include_router(auth.router)
app.include_router(cron.router)
app.include_router(setup.router)
