"""Typed, scoped server-sent event envelopes for chat and artifacts."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

EVENT_TYPES = frozenset(
    {
        "ready",
        "token",
        "status",
        "tool_started",
        "tool_completed",
        "approval_required",
        "memory_proposed",
        "artifact_started",
        "artifact_progress",
        "artifact_chart",
        "artifact_image",
        "artifact_completed",
        "artifact_failed",
        "error",
        "done",
    }
)

FAILURE_TERMINAL_EVENTS = frozenset({"error", "artifact_failed"})


class SSEPayloadError(ValueError):
    """Raised when an SSE event name or payload does not match the protocol."""


def sse_event(
    event: str,
    data: Mapping[str, Any],
    *,
    person_id: str,
    request_id: str,
    conversation_id: str | None = None,
    artifact_id: str | None = None,
) -> str:
    if event not in EVENT_TYPES:
        raise SSEPayloadError(f"Unknown SSE event type: {event}.")
    if not isinstance(data, Mapping):
        raise SSEPayloadError("SSE event data must be a JSON object.")
    payload: dict[str, Any] = dict(data)
    payload["person_id"] = person_id
    payload["conversation_id"] = conversation_id
    payload["request_id"] = request_id
    if artifact_id is not None:
        payload["artifact_id"] = artifact_id
    try:
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise SSEPayloadError("SSE event data is not JSON serializable.") from exc
    if "\n" in encoded or "\r" in encoded:
        raise SSEPayloadError("SSE event data contains forbidden line breaks.")
    return f"event: {event}\ndata: {encoded}\n\n"
