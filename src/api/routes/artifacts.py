from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.artifacts import ArtifactService, artifact_to_dict
from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.models import new_id
from src.api.schemas import ArtifactCreate, ArtifactExportOut, ArtifactOut
from src.api.security import Principal, authenticated_principal
from src.api.sse import sse_event

router = APIRouter(prefix="/v1/artifacts", tags=["artifacts"])
service = ArtifactService()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def _out(artifact: object) -> ArtifactOut:
    return ArtifactOut(**artifact_to_dict(artifact))  # type: ignore[arg-type]


@router.post("", response_model=ArtifactOut, status_code=201)
async def create_artifact(
    payload: ArtifactCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ArtifactOut:
    artifact = await service.create_artifact(session, principal, payload, settings)
    return _out(artifact)


@router.post("/stream")
async def stream_artifact(
    payload: ArtifactCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> StreamingResponse:
    # Authorization and payload validation happen before the stream opens so
    # malformed or unauthorized requests receive normal safe HTTP errors.
    prepared = await service.prepare_create(session, principal, payload)
    artifact_id = new_id()
    request_id = payload.request_id or uuid.uuid4().hex
    scope = {
        "person_id": principal.person_id,
        "request_id": request_id,
        "conversation_id": payload.conversation_id,
    }

    async def events() -> AsyncIterator[str]:
        yield sse_event(
            "ready", {"status": "connected"}, artifact_id=artifact_id, **scope
        )
        yield sse_event(
            "artifact_started",
            {"artifact_type": payload.artifact_type, "title": payload.title},
            artifact_id=artifact_id,
            **scope,
        )
        yield sse_event(
            "artifact_progress",
            {
                "stage": "generating"
                if prepared.artifact_type == "image"
                else "validating",
                "status": "pending",
            },
            artifact_id=artifact_id,
            **scope,
        )
        try:
            artifact = await service.create_prepared(
                session, principal, prepared, settings, artifact_id=artifact_id
            )
        except asyncio.CancelledError:
            await session.rollback()
            raise
        except Exception:  # noqa: BLE001 - stream failures must be explicit and terminal
            await session.rollback()
            yield sse_event(
                "artifact_failed",
                {
                    "status": "failed",
                    "error_code": "artifact_unavailable",
                    "error_message": "The artifact could not be created.",
                },
                artifact_id=artifact_id,
                **scope,
            )
            yield sse_event(
                "error",
                {
                    "code": "artifact_unavailable",
                    "message": "The artifact could not be created.",
                    "terminal": True,
                },
                artifact_id=artifact_id,
                **scope,
            )
            return
        data = artifact_to_dict(artifact)
        if artifact.status == "ready":
            yield sse_event(
                "artifact_progress",
                {"stage": "completed", "status": "ready"},
                artifact_id=artifact_id,
                **scope,
            )
            if artifact.artifact_type == "chart":
                yield sse_event(
                    "artifact_chart",
                    {"chart": data["payload"], "artifact": data},
                    artifact_id=artifact_id,
                    **scope,
                )
            elif artifact.artifact_type == "image":
                yield sse_event(
                    "artifact_image",
                    {"artifact": data},
                    artifact_id=artifact_id,
                    **scope,
                )
            yield sse_event(
                "artifact_completed",
                {"status": "ready", "artifact": data},
                artifact_id=artifact_id,
                **scope,
            )
            yield sse_event("done", {"status": "complete"}, artifact_id=artifact_id, **scope)
        else:
            yield sse_event(
                "artifact_progress",
                {"stage": "failed", "status": "failed"},
                artifact_id=artifact_id,
                **scope,
            )
            yield sse_event(
                "artifact_failed",
                {
                    "status": "failed",
                    "error_code": artifact.error_code or "artifact_failed",
                    "error_message": artifact.error_message or "Artifact generation failed.",
                    "artifact": data,
                },
                artifact_id=artifact_id,
                **scope,
            )
            yield sse_event(
                "error",
                {
                    "code": artifact.error_code or "artifact_failed",
                    "message": artifact.error_message or "Artifact generation failed.",
                    "terminal": True,
                },
                artifact_id=artifact_id,
                **scope,
            )

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("", response_model=list[ArtifactOut])
async def list_artifacts(
    conversation_id: str = Query(min_length=1, max_length=36),
    limit: int = Query(default=100, ge=1, le=200),
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ArtifactOut]:
    items = await service.list_artifacts(
        session, principal, conversation_id, limit=limit
    )
    return [_out(item) for item in items]


@router.get("/{artifact_id}", response_model=ArtifactOut)
async def get_artifact(
    artifact_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ArtifactOut:
    artifact = await service.get_artifact(session, principal, artifact_id)
    return _out(artifact)


@router.get("/{artifact_id}/export", response_model=ArtifactExportOut)
async def export_artifact(
    artifact_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ArtifactExportOut:
    exported = await service.export_artifact(session, principal, artifact_id)
    return ArtifactExportOut(**exported)


@router.get("/{artifact_id}/content")
async def artifact_content(
    artifact_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> Response:
    content, media_type = await service.read_content(
        session, principal, artifact_id, settings
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'inline; filename="{artifact_id}"',
        },
    )


@router.post("/{artifact_id}/retry", response_model=ArtifactOut)
async def retry_artifact(
    artifact_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ArtifactOut:
    artifact = await service.retry_artifact(session, principal, artifact_id, settings)
    return _out(artifact)


@router.delete("/{artifact_id}", status_code=204)
async def delete_artifact(
    artifact_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    await service.delete_artifact(session, principal, artifact_id)
    return Response(status_code=204)
