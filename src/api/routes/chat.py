import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.policy import authorize_public_chat
from src.api.schemas import ChatRequest
from src.api.security import Principal, authenticated_principal
from src.gateway.openai_compatible import OpenAICompatibleGateway, ProviderNotConfigured

router = APIRouter(prefix="/v1/chat", tags=["chat"])


def sse(event: str, payload: dict[str, str]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


@router.post("/stream")
async def stream_chat(
    request: ChatRequest,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> StreamingResponse:
    await authorize_public_chat(session, principal)
    gateway = OpenAICompatibleGateway(settings)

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
                {
                    "code": "provider_error",
                    "message": "The configured provider did not complete the request.",
                },
            )
        else:
            yield sse("done", {"status": "complete"})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
