from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.api.audit import AuditUnavailable
from src.api.config import get_settings
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.policy import PolicyDenied, PolicyUnavailable
from src.api.routes import admin, chat, health, memory
from src.memory.service import MemoryUnavailable

settings = get_settings()
app = FastAPI(title="Remy API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["*"],
)


@app.exception_handler(PolicyDenied)
async def policy_denied_handler(request: Request, exc: PolicyDenied) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(PolicyUnavailable)
async def policy_unavailable_handler(request: Request, exc: PolicyUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(MemoryUnavailable)
async def memory_unavailable_handler(request: Request, exc: MemoryUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(AuditUnavailable)
async def audit_unavailable_handler(request: Request, exc: AuditUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(ResourceNotFound)
async def not_found_handler(request: Request, exc: ResourceNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(InvalidRequest)
async def invalid_request_handler(request: Request, exc: InvalidRequest) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


app.include_router(health.router)
app.include_router(chat.router)
app.include_router(memory.router)
app.include_router(admin.router)
