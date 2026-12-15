import json
from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from src.api.config import get_settings
from src.api.schemas import ChatRequest
from src.gateway.openai_compatible import OpenAICompatibleGateway, ProviderNotConfigured

router = APIRouter(prefix="/v1/chat", tags=["chat"])


def sse(event: str, payload: dict[str, str]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


@router.post("/stream")
async def stream_chat(request: ChatRequest) -> StreamingResponse:
    gateway = OpenAICompatibleGateway(get_settings())

    async def events() -> AsyncIterator[str]:
        yield sse("ready", {"status": "connected"})
        try:
            async for token in gateway.stream(request.messages):
                yield sse("token", {"text": token})
        except ProviderNotConfigured as error:
            yield sse("error", {"code": "provider_not_configured", "message": str(error)})
        except Exception:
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
