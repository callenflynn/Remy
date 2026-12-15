import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.audit import AuditUnavailable, record_audit
from src.api.config import get_settings
from src.api.db import get_session
from src.api.schemas import ChatRequest
from src.api.security import (
    AccessDenied,
    Capability,
    Principal,
    authenticated_principal,
    require_capability,
)
from src.gateway.openai_compatible import OpenAICompatibleGateway, ProviderNotConfigured

router = APIRouter(prefix="/v1/chat", tags=["chat"])


def sse(event: str, payload: dict[str, str]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


@router.post("/stream")
async def stream_chat(
    request: ChatRequest,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> StreamingResponse:
    try:
        require_capability(principal, Capability.CHAT)
    except AccessDenied as error:
        try:
            await record_audit(
                session,
                actor_id=principal.subject_id,
                action="chat.stream",
                decision="denied",
                resource="chat",
                reason=str(error),
            )
        except AuditUnavailable as audit_error:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(audit_error)) from audit_error
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(error)) from error

    try:
        await record_audit(
            session,
            actor_id=principal.subject_id,
            action="chat.stream",
            decision="allowed",
            resource="chat",
            reason=f"authenticated rank {principal.rank}",
        )
    except AuditUnavailable as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error

    gateway = OpenAICompatibleGateway(get_settings())

    async def events() -> AsyncIterator[str]:
        yield sse("ready", {"status": "connected"})
        try:
            async for token in gateway.stream(request.messages):
                yield sse("token", {"text": token})
        except ProviderNotConfigured as error:
            yield sse("error", {"code": "provider_not_configured", "message": str(error)})
        except Exception:  # noqa: BLE001 - provider failures are intentionally redacted
            yield sse(
                "error",
                {"code": "provider_error", "message": "The configured provider did not complete the request."},
            )
        else:
            yield sse("done", {"status": "complete"})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
