import asyncio
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.policy import authorize_memory_read, authorize_public_chat
from src.api.schemas import ChatRequest
from src.api.security import Principal, authenticated_principal
from src.api.sse import sse_event
from src.gateway.hermes_gateway import GatewayEvent, HermesGateway
from src.gateway.openai_compatible import ProviderNotConfigured

router = APIRouter(prefix="/v1/chat", tags=["chat"])


@router.post("/stream")
async def stream_chat(
    request: ChatRequest,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> StreamingResponse:
    if request.conversation_id is not None:
        await authorize_memory_read(
            session,
            principal,
            request.conversation_id,
            action="chat.conversation.authorize",
        )
    authorization = await authorize_public_chat(session, principal)
    gateway = HermesGateway(settings)
    request_id = request.request_id or uuid.uuid4().hex
    scope = {
        "person_id": principal.person_id,
        "request_id": request_id,
        "conversation_id": request.conversation_id,
    }

    async def events() -> AsyncIterator[str]:
        yield sse_event("ready", {"status": "connected"}, **scope)
        try:
            async for item in gateway.stream(
                request.messages,
                principal=principal,
                capabilities=authorization.capabilities,
                conversation_id=request.conversation_id,
            ):
                if isinstance(item, GatewayEvent):
                    yield sse_event(item.event, item.data, **scope)
                else:
                    yield sse_event("token", {"text": item}, **scope)
        except ProviderNotConfigured as error:
            yield sse_event(
                "error",
                {
                    "code": "provider_not_configured",
                    "message": str(error),
                    "terminal": True,
                },
                **scope,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - provider/agent failures are intentionally redacted
            yield sse_event(
                "error",
                {
                    "code": "provider_error",
                    "message": "The configured provider did not complete the request.",
                    "terminal": True,
                },
                **scope,
            )
        else:
            yield sse_event("done", {"status": "complete", "terminal": True}, **scope)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
