from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import func, select

from src.api import artifacts as artifacts_module
from src.api.main import app
from src.api.models import Artifact
from src.api.routes import chat as chat_module
from src.api.sse import SSEPayloadError, sse_event
from src.gateway.image_provider import ImageGenerationResult, ImageProviderError
from tests.support import audit_events, auth

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def parse_sse(text: str) -> list[dict]:
    events: list[dict] = []
    for frame in text.strip().split("\n\n"):
        if not frame.strip():
            continue
        lines = frame.splitlines()
        event_name = next(line[len("event: "):] for line in lines if line.startswith("event: "))
        data_line = next(line[len("data: "):] for line in lines if line.startswith("data: "))
        events.append({"event": event_name, "data": json.loads(data_line)})
    return events


async def _conversation(client, token: str = "owner-secret", title: str = "SSE") -> str:
    response = await client.post(
        "/v1/memory/conversations", json={"title": title}, headers=auth(token)
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _grant(client, seeded, capability: str, scope: str) -> str:
    response = await client.post(
        "/v1/grants",
        json={
            "person_id": seeded.trusted_id,
            "capability": capability,
            "resource_scope": scope,
            "reason": "sse test",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _chart_payload() -> dict:
    return {
        "chart_type": "line",
        "title": "Trend",
        "labels": ["Q1", "Q2"],
        "series": [{"name": "Users", "values": [1, 2]}],
    }


def _stored_files(root: str) -> list[Path]:
    base = Path(root)
    if not base.exists():
        return []
    return [path for path in base.rglob("*") if path.is_file()]


class FakeImageProvider:
    def __init__(self, *, error: Exception | None = None):
        self.error = error

    async def generate(self, request):
        if self.error is not None:
            raise self.error
        return ImageGenerationResult(
            content=PNG_BYTES,
            media_type="image/png",
            provider="fake-image",
            model="fake-image-model",
        )


class FakeStreamGateway:
    def __init__(self, settings) -> None:
        self.settings = settings

    async def stream(self, messages):
        yield "Hel"
        yield "lo"


class FailingStreamGateway:
    def __init__(self, settings) -> None:
        self.settings = settings

    async def stream(self, messages):
        yield "partial"
        raise RuntimeError("provider failure sk-secret-value123")


def test_sse_envelope_requires_known_event_and_preserves_scope() -> None:
    frame = sse_event(
        "token",
        {"text": "hi", "person_id": "spoofed", "conversation_id": "spoofed"},
        person_id="person-real",
        request_id="req-1",
        conversation_id="conv-1",
        artifact_id="art-1",
    )
    parsed = parse_sse(frame)
    assert parsed[0]["event"] == "token"
    data = parsed[0]["data"]
    assert data["text"] == "hi"
    assert data["person_id"] == "person-real"
    assert data["conversation_id"] == "conv-1"
    assert data["request_id"] == "req-1"
    assert data["artifact_id"] == "art-1"
    with pytest.raises(SSEPayloadError):
        sse_event("unknown", {}, person_id="p", request_id="r")
    with pytest.raises(SSEPayloadError):
        sse_event("token", ["not", "mapping"], person_id="p", request_id="r")  # type: ignore[arg-type]
    with pytest.raises(SSEPayloadError):
        sse_event("token", {"bad": object()}, person_id="p", request_id="r")


async def test_chat_sse_scoped_envelope_and_conversation_boundary(client, seeded) -> None:
    conversation_a = await _conversation(client, title="Chat A")
    conversation_b = await _conversation(client, title="Chat B")
    response = await client.post(
        "/v1/chat/stream",
        json={
            "conversation_id": conversation_a,
            "request_id": "req-owner-1",
            "messages": [{"role": "user", "content": "hello"}],
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 200
    events = parse_sse(response.text)
    assert [item["event"] for item in events] == ["ready", "error"]
    for item in events:
        assert item["data"]["person_id"] == seeded.owner_id
        assert item["data"]["conversation_id"] == conversation_a
        assert item["data"]["request_id"] == "req-owner-1"
        assert "artifact_id" not in item["data"]
    assert events[0]["data"]["status"] == "connected"
    assert events[1]["data"]["code"] == "provider_not_configured"
    assert events[1]["data"]["terminal"] is True
    assert "event: done" not in response.text
    assert "event: token" not in response.text

    public_denied = await client.post(
        "/v1/chat/stream",
        json={
            "conversation_id": conversation_a,
            "messages": [{"role": "user", "content": "hello"}],
        },
        headers=auth("public-secret"),
    )
    assert public_denied.status_code == 403
    assert "event: ready" not in public_denied.text

    friend_denied = await client.post(
        "/v1/chat/stream",
        json={
            "conversation_id": conversation_a,
            "messages": [{"role": "user", "content": "hello"}],
        },
        headers=auth("friend-secret"),
    )
    assert friend_denied.status_code == 403
    await _grant(client, seeded, "memory:read", f"conversation:{conversation_a}")
    friend_allowed = await client.post(
        "/v1/chat/stream",
        json={
            "conversation_id": conversation_a,
            "messages": [{"role": "user", "content": "hello"}],
        },
        headers=auth("friend-secret"),
    )
    assert friend_allowed.status_code == 200
    friend_events = parse_sse(friend_allowed.text)
    assert [item["event"] for item in friend_events] == ["ready", "error"]
    assert all(
        item["data"]["person_id"] == seeded.trusted_id
        and item["data"]["conversation_id"] == conversation_a
        for item in friend_events
    )
    friend_cross = await client.post(
        "/v1/chat/stream",
        json={
            "conversation_id": conversation_b,
            "messages": [{"role": "user", "content": "hello"}],
        },
        headers=auth("friend-secret"),
    )
    assert friend_cross.status_code == 403
    assert "event: ready" not in friend_cross.text


async def test_chat_sse_tokens_failure_and_malformed_payloads(
    client, seeded, monkeypatch
) -> None:
    monkeypatch.setattr(chat_module, "OpenAICompatibleGateway", FakeStreamGateway)
    response = await client.post(
        "/v1/chat/stream",
        json={
            "request_id": "req-tokens",
            "messages": [{"role": "user", "content": "hello"}],
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 200
    events = parse_sse(response.text)
    assert [item["event"] for item in events] == ["ready", "token", "token", "done"]
    assert [item["data"]["text"] for item in events[1:3]] == ["Hel", "lo"]
    for item in events:
        assert item["data"]["person_id"] == seeded.owner_id
        assert item["data"]["conversation_id"] is None
        assert item["data"]["request_id"] == "req-tokens"
    assert events[-1]["data"]["status"] == "complete"
    assert events[-1]["data"]["terminal"] is True
    assert "event: error" not in response.text

    monkeypatch.setattr(chat_module, "OpenAICompatibleGateway", FailingStreamGateway)
    failed = await client.post(
        "/v1/chat/stream",
        json={
            "request_id": "req-fail",
            "messages": [{"role": "user", "content": "hello"}],
        },
        headers=auth("owner-secret"),
    )
    assert failed.status_code == 200
    failed_events = parse_sse(failed.text)
    assert [item["event"] for item in failed_events] == ["ready", "token", "error"]
    assert failed_events[-1]["data"]["code"] == "provider_error"
    assert failed_events[-1]["data"]["terminal"] is True
    assert "sk-secret-value123" not in failed.text
    assert "event: done" not in failed.text

    for payload in (
        {},
        {"messages": []},
        {"messages": [{"role": "invalid", "content": "hello"}]},
        {
            "request_id": "bad request id",
            "messages": [{"role": "user", "content": "hello"}],
        },
        {"messages": [{"role": "system", "content": ""}]},
    ):
        malformed = await client.post(
            "/v1/chat/stream", json=payload, headers=auth("owner-secret")
        )
        assert malformed.status_code == 422
        assert "event: ready" not in malformed.text


async def test_chat_sse_disconnect_cancels_provider_stream(client, seeded, monkeypatch) -> None:
    cancelled = asyncio.Event()

    class SlowGateway:
        def __init__(self, settings) -> None:
            self.settings = settings

        async def stream(self, messages):
            try:
                yield "first"
                await asyncio.sleep(30)
            finally:
                cancelled.set()

    monkeypatch.setattr(chat_module, "OpenAICompatibleGateway", SlowGateway)
    body = json.dumps({"messages": [{"role": "user", "content": "hello"}]}).encode()
    request_sent = False
    queue: asyncio.Queue[dict] = asyncio.Queue()
    sent: list[dict] = []

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await queue.get()

    async def send(message: dict) -> None:
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            queue.put_nowait({"type": "http.disconnect"})

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/stream",
        "raw_path": b"/v1/chat/stream",
        "query_string": b"",
        "headers": [
            (b"authorization", b"Bearer owner-secret"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "client": ("test", 123),
        "server": ("test", 80),
        "root_path": "",
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=5)
    assert cancelled.is_set()
    chunks = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    assert b"event: ready" in chunks
    assert b"event: done" not in chunks


async def test_artifact_sse_chart_order_scope_and_validation(client, seeded) -> None:
    conversation_id = await _conversation(client, title="Chart session")
    other_conversation = await _conversation(client, title="Other session")
    other = await client.post(
        "/v1/artifacts",
        json={
            "conversation_id": other_conversation,
            "artifact_type": "text",
            "title": "Other private artifact",
            "payload": {"content": "other session private marker"},
        },
        headers=auth("owner-secret"),
    )
    assert other.status_code == 201

    response = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "chart",
            "title": "Revenue chart",
            "payload": _chart_payload(),
            "request_id": "art-req-1",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 200, response.text
    events = parse_sse(response.text)
    assert [item["event"] for item in events] == [
        "ready",
        "artifact_started",
        "artifact_progress",
        "artifact_progress",
        "artifact_chart",
        "artifact_completed",
        "done",
    ]
    artifact_id = events[1]["data"]["artifact_id"]
    assert artifact_id
    for item in events:
        assert item["data"]["person_id"] == seeded.owner_id
        assert item["data"]["conversation_id"] == conversation_id
        assert item["data"]["request_id"] == "art-req-1"
        assert item["data"]["artifact_id"] == artifact_id
    progress = [item["data"] for item in events if item["event"] == "artifact_progress"]
    assert [entry["stage"] for entry in progress] == ["validating", "completed"]
    chart_event = next(item for item in events if item["event"] == "artifact_chart")
    assert chart_event["data"]["chart"]["chart_type"] == "line"
    assert chart_event["data"]["chart"]["series"] == [
        {"name": "Users", "labels": ["Q1", "Q2"], "values": [1, 2]}
    ]
    completed = next(item for item in events if item["event"] == "artifact_completed")
    assert completed["data"]["status"] == "ready"
    assert completed["data"]["artifact"]["status"] == "ready"
    assert events[-1]["data"]["status"] == "complete"
    assert "other session private marker" not in response.text
    assert "event: error" not in response.text
    async with seeded.database.Session() as session:
        stored = await session.get(Artifact, artifact_id)
    assert stored is not None and stored.status == "ready"
    assert stored.conversation_id == conversation_id
    assert stored.owner_person_id == seeded.owner_id

    before = await audit_events(seeded.database, action="artifact.create")
    malformed = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "chart",
            "title": "Bad chart",
            "payload": {
                "chart_type": "line",
                "title": "<script>alert(1)</script>",
                "labels": ["Q1"],
                "series": [{"values": [1]}],
            },
        },
        headers=auth("owner-secret"),
    )
    assert malformed.status_code == 400
    assert "event: ready" not in malformed.text
    assert "<script>" not in malformed.text
    assert len(await audit_events(seeded.database, action="artifact.create")) == len(before)

    friend = auth("friend-secret")
    friend_denied = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "chart",
            "title": "Friend chart",
            "payload": _chart_payload(),
        },
        headers=friend,
    )
    assert friend_denied.status_code == 403
    assert "event: ready" not in friend_denied.text
    await _grant(client, seeded, "memory:read", f"conversation:{conversation_id}")
    friend_read_only = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "chart",
            "title": "Friend chart",
            "payload": _chart_payload(),
        },
        headers=friend,
    )
    assert friend_read_only.status_code == 403
    await _grant(client, seeded, "memory:write", f"conversation:{conversation_id}")
    friend_other = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": other_conversation,
            "artifact_type": "chart",
            "title": "Cross session chart",
            "payload": _chart_payload(),
        },
        headers=friend,
    )
    assert friend_other.status_code == 403
    public_denied = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "chart",
            "title": "Public chart",
            "payload": _chart_payload(),
        },
        headers=auth("public-secret"),
    )
    assert public_denied.status_code == 403


async def test_artifact_sse_image_failures_and_success_are_terminal(
    client, seeded, monkeypatch
) -> None:
    conversation_id = await _conversation(client, title="Image session")
    unavailable = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "image",
            "title": "Unavailable image",
            "payload": {"prompt": "private prompt marker"},
            "request_id": "img-none",
        },
        headers=auth("owner-secret"),
    )
    assert unavailable.status_code == 200
    events = parse_sse(unavailable.text)
    assert [item["event"] for item in events] == [
        "ready",
        "artifact_started",
        "artifact_progress",
        "artifact_progress",
        "artifact_failed",
        "error",
    ]
    failed = next(item for item in events if item["event"] == "artifact_failed")
    assert failed["data"]["error_code"] == "provider_not_configured"
    assert failed["data"]["status"] == "failed"
    assert failed["data"]["artifact"]["status"] == "failed"
    assert failed["data"]["artifact"]["content_url"] is None
    assert events[-1]["data"]["code"] == "provider_not_configured"
    assert events[-1]["data"]["terminal"] is True
    artifact_id = events[1]["data"]["artifact_id"]
    assert all(item["data"]["artifact_id"] == artifact_id for item in events)
    assert "event: artifact_image" not in unavailable.text
    assert "event: done" not in unavailable.text
    assert _stored_files(seeded.settings.artifact_storage_dir) == []
    async with seeded.database.Session() as session:
        stored = await session.get(Artifact, artifact_id)
    assert stored is not None and stored.status == "failed"
    assert stored.error_code == "provider_not_configured"
    create_events = await audit_events(seeded.database, action="artifact.create")
    assert len(create_events) == 1
    assert "private prompt marker" not in (create_events[0].metadata_json or "")

    fake = FakeImageProvider()
    monkeypatch.setattr(artifacts_module, "get_image_provider", lambda settings: fake)
    success = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "image",
            "title": "Ready image",
            "payload": {"prompt": "draw something real"},
            "alt_text": "Real generated image",
            "request_id": "img-ok",
        },
        headers=auth("owner-secret"),
    )
    assert success.status_code == 200
    ok_events = parse_sse(success.text)
    assert [item["event"] for item in ok_events] == [
        "ready",
        "artifact_started",
        "artifact_progress",
        "artifact_progress",
        "artifact_image",
        "artifact_completed",
        "done",
    ]
    image_event = next(item for item in ok_events if item["event"] == "artifact_image")
    ok_id = image_event["data"]["artifact_id"]
    assert image_event["data"]["artifact"]["status"] == "ready"
    assert image_event["data"]["artifact"]["content_url"] == f"/v1/artifacts/{ok_id}/content"
    assert image_event["data"]["artifact"]["alt_text"] == "Real generated image"
    content = await client.get(
        f"/v1/artifacts/{ok_id}/content", headers=auth("owner-secret")
    )
    assert content.status_code == 200
    assert content.content == PNG_BYTES
    assert len(_stored_files(seeded.settings.artifact_storage_dir)) == 1

    broken = FakeImageProvider(error=ImageProviderError("secret provider detail"))
    monkeypatch.setattr(artifacts_module, "get_image_provider", lambda settings: broken)
    failure = await client.post(
        "/v1/artifacts/stream",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "image",
            "title": "Broken image",
            "payload": {"prompt": "will fail"},
            "request_id": "img-fail",
        },
        headers=auth("owner-secret"),
    )
    assert failure.status_code == 200
    failed_events = parse_sse(failure.text)
    assert [item["event"] for item in failed_events] == [
        "ready",
        "artifact_started",
        "artifact_progress",
        "artifact_progress",
        "artifact_failed",
        "error",
    ]
    assert failed_events[-2]["data"]["error_code"] == "image_provider_error"
    assert failed_events[-1]["data"]["terminal"] is True
    assert "secret provider detail" not in failure.text
    assert "event: artifact_image" not in failure.text
    assert "event: done" not in failure.text


async def test_artifact_sse_disconnect_rolls_back_pending_artifact(
    client, seeded, monkeypatch
) -> None:
    conversation_id = await _conversation(client, title="Cancel session")
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class SlowProvider:
        async def generate(self, request):
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()
            raise ImageProviderError("unreachable")

    monkeypatch.setattr(artifacts_module, "get_image_provider", lambda settings: SlowProvider())
    body = json.dumps(
        {
            "conversation_id": conversation_id,
            "artifact_type": "image",
            "title": "Cancelled image",
            "payload": {"prompt": "cancel me"},
        }
    ).encode()
    request_sent = False
    queue: asyncio.Queue[dict] = asyncio.Queue()
    sent: list[dict] = []

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await queue.get()

    async def send(message: dict) -> None:
        sent.append(message)

    async def disconnect_when_started() -> None:
        await started.wait()
        await queue.put({"type": "http.disconnect"})

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/artifacts/stream",
        "raw_path": b"/v1/artifacts/stream",
        "query_string": b"",
        "headers": [
            (b"authorization", b"Bearer owner-secret"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "client": ("test", 123),
        "server": ("test", 80),
        "root_path": "",
    }
    disconnect_task = asyncio.create_task(disconnect_when_started())
    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=5)
    finally:
        disconnect_task.cancel()
    assert started.is_set()
    assert cancelled.is_set()
    chunks = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    assert b"event: artifact_started" in chunks
    assert b"event: artifact_completed" not in chunks
    assert b"event: done" not in chunks
    async with seeded.database.Session() as session:
        count = await session.scalar(select(func.count()).select_from(Artifact))
    assert count == 0
    assert _stored_files(seeded.settings.artifact_storage_dir) == []
