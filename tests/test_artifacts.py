from __future__ import annotations

from pathlib import Path

from sqlalchemy import func, select

from src.api import artifacts as artifacts_module
from src.api.audit import AuditUnavailable
from src.api.models import Artifact, new_id, utc_now
from src.gateway.image_provider import (
    ImageGenerationResult,
    ImageModerationError,
    ImageProviderError,
)
from tests.support import audit_events, auth, create_conversation_with_message, metadata

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


async def _conversation(client, token: str = "owner-secret", title: str = "Artifacts") -> str:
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
            "reason": "artifact test",
        },
        headers=auth("owner-secret"),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _create(client, conversation_id: str, **overrides) -> dict:
    payload = {
        "conversation_id": conversation_id,
        "artifact_type": "markdown",
        "title": "Notes",
        "payload": {"content": "# Notes\n\n- first\n- second"},
    }
    payload.update(overrides)
    response = await client.post(
        "/v1/artifacts", json=payload, headers=auth("owner-secret")
    )
    return response


def _chart_payload() -> dict:
    return {
        "chart_type": "bar",
        "title": "Revenue",
        "labels": ["Jan", "Feb"],
        "series": [{"name": "USD", "values": [10, 20]}],
        "x_axis_label": "Month",
        "y_axis_label": "USD",
    }


class FakeImageProvider:
    def __init__(self, *, content: bytes = PNG_BYTES, media_type: str = "image/png", model: str = "fake-image-model", error: Exception | None = None):
        self.content = content
        self.media_type = media_type
        self.model = model
        self.error = error
        self.requests: list[object] = []

    async def generate(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ImageGenerationResult(
            content=self.content,
            media_type=self.media_type,
            provider="fake-image",
            model=self.model,
        )


def _stored_files(root: str) -> list[Path]:
    base = Path(root)
    if not base.exists():
        return []
    return [path for path in base.rglob("*") if path.is_file()]


async def test_non_image_artifacts_validate_and_store(client, seeded) -> None:
    conversation_id = await _conversation(client)
    _, message_id = await create_conversation_with_message(
        seeded.database, seeded.owner_id, "Source", "source message"
    )
    async with seeded.database.Session() as session:
        from src.api.models import Message

        source_message = Message(
            id=new_id(),
            conversation_id=conversation_id,
            actor_person_id=seeded.owner_id,
            role="assistant",
            content="assistant message",
            provenance="stated",
            source="chat",
            observed_at=utc_now(),
            created_at=utc_now(),
        )
        session.add(source_message)
        await session.commit()
        valid_message_id = source_message.id

    chart = await _create(
        client,
        conversation_id,
        artifact_type="chart",
        title="Revenue chart",
        payload=_chart_payload(),
    )
    assert chart.status_code == 201, chart.text
    chart_body = chart.json()
    assert chart_body["status"] == "ready"
    assert chart_body["payload"]["chart_type"] == "bar"
    assert chart_body["content_url"] is None

    table = await _create(
        client,
        conversation_id,
        artifact_type="table",
        title="Counts",
        payload={"columns": ["Name", "Count"], "rows": [["Ada", 1], ["Grace", 2]]},
    )
    assert table.status_code == 201
    assert table.json()["payload"]["rows"] == [["Ada", 1], ["Grace", 2]]

    code = await _create(
        client,
        conversation_id,
        artifact_type="code",
        title="Example",
        payload={"content": "print('hello')", "language": "python"},
    )
    assert code.status_code == 201
    assert code.json()["payload"] == {"content": "print('hello')", "language": "python"}

    file_artifact = await _create(
        client,
        conversation_id,
        artifact_type="file",
        title="Readme",
        payload={
            "filename": "notes.txt",
            "media_type": "text/plain",
            "content": "plain text",
        },
    )
    assert file_artifact.status_code == 201
    assert file_artifact.json()["payload"]["filename"] == "notes.txt"

    for artifact_type in ("text", "markdown"):
        item = await _create(
            client,
            conversation_id,
            artifact_type=artifact_type,
            title=f"{artifact_type} title",
            payload={"content": "Safe content"},
            source_message_id=valid_message_id,
            provenance="agent",
        )
        assert item.status_code == 201, item.text
        assert item.json()["owner_person_id"] == seeded.owner_id
        assert item.json()["conversation_id"] == conversation_id
        assert item.json()["source_message_id"] == valid_message_id
        assert item.json()["provenance"] == "agent"

    bad_source = await _create(
        client,
        conversation_id,
        payload={"content": "safe"},
        source_message_id=message_id,
    )
    assert bad_source.status_code == 400
    bad_chart = await _create(
        client,
        conversation_id,
        artifact_type="chart",
        title="Bad chart",
        payload={"chart_type": "line", "title": "<script>alert(1)</script>", "labels": ["a"], "series": [{"values": [1]}]},
    )
    assert bad_chart.status_code == 400
    assert "<script>" not in bad_chart.text
    executable = await _create(
        client,
        conversation_id,
        artifact_type="markdown",
        title="Unsafe",
        payload={"content": "<script>alert(1)</script>"},
    )
    assert executable.status_code == 400
    secret = await _create(
        client,
        conversation_id,
        artifact_type="text",
        title="Secret",
        payload={"content": "token sk-secret-value123"},
    )
    assert secret.status_code == 400
    assert "sk-secret-value123" not in secret.text
    bad_title = await _create(client, conversation_id, title="<b>Title</b>")
    assert bad_title.status_code == 400
    extra_field = await client.post(
        "/v1/artifacts",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "text",
            "title": "Extra",
            "payload": {"content": "x"},
            "unexpected": True,
        },
        headers=auth("owner-secret"),
    )
    assert extra_field.status_code == 422
    invalid_type = await client.post(
        "/v1/artifacts",
        json={
            "conversation_id": conversation_id,
            "artifact_type": "html",
            "title": "Nope",
            "payload": {"content": "x"},
        },
        headers=auth("owner-secret"),
    )
    assert invalid_type.status_code == 422

    created_events = await audit_events(seeded.database, action="artifact.create")
    assert len(created_events) == 6
    for event in created_events:
        data = metadata(event)
        assert data["actor_person_id"] == seeded.owner_id
        assert "payload_sha256" in data
        assert "Safe content" not in (event.metadata_json or "")
        assert "plain text" not in (event.metadata_json or "")


async def test_artifact_authorization_scope_sharing_and_session_isolation(
    client, seeded
) -> None:
    conversation_a = await _conversation(client, title="A")
    conversation_b = await _conversation(client, title="B")
    artifact_a = (await _create(client, conversation_a, title="A artifact")).json()
    artifact_b = (await _create(client, conversation_b, title="B artifact")).json()
    owner = auth("owner-secret")

    listing = await client.get(
        f"/v1/artifacts?conversation_id={conversation_a}", headers=owner
    )
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [artifact_a["id"]]

    for token in ("friend-secret", "public-secret"):
        headers = auth(token)
        for response in (
            await client.get(f"/v1/artifacts?conversation_id={conversation_a}", headers=headers),
            await client.get(f"/v1/artifacts/{artifact_a['id']}", headers=headers),
            await client.get(f"/v1/artifacts/{artifact_a['id']}/export", headers=headers),
            await client.delete(f"/v1/artifacts/{artifact_a['id']}", headers=headers),
            await client.post(f"/v1/artifacts/{artifact_a['id']}/retry", headers=headers),
        ):
            assert response.status_code == 403, response.text
            assert "A artifact" not in response.text
        create_attempt = await client.post(
            "/v1/artifacts",
            json={
                "conversation_id": conversation_a,
                "artifact_type": "text",
                "title": "Intrusion",
                "payload": {"content": "nope"},
            },
            headers=headers,
        )
        assert create_attempt.status_code == 403

    await _grant(client, seeded, "memory:read", f"conversation:{conversation_a}")
    friend = auth("friend-secret")
    assert (
        await client.get(f"/v1/artifacts/{artifact_a['id']}", headers=friend)
    ).status_code == 200
    assert (
        await client.get(f"/v1/artifacts/{artifact_b['id']}", headers=friend)
    ).status_code == 403
    assert (
        await client.get(
            f"/v1/artifacts?conversation_id={conversation_b}", headers=friend
        )
    ).status_code == 403
    export = await client.get(
        f"/v1/artifacts/{artifact_a['id']}/export", headers=friend
    )
    assert export.status_code == 200
    assert export.json()["payload"]["content"] == "# Notes\n\n- first\n- second"

    friend_create_denied = await client.post(
        "/v1/artifacts",
        json={
            "conversation_id": conversation_a,
            "artifact_type": "text",
            "title": "Needs write",
            "payload": {"content": "nope"},
        },
        headers=friend,
    )
    assert friend_create_denied.status_code == 403

    await _grant(client, seeded, "memory:write", f"conversation:{conversation_a}")
    friend_artifact = (
        await client.post(
            "/v1/artifacts",
            json={
                "conversation_id": conversation_a,
                "artifact_type": "text",
                "title": "Friend artifact",
                "payload": {"content": "friend content"},
            },
            headers=friend,
        )
    )
    assert friend_artifact.status_code == 201, friend_artifact.text
    friend_artifact_id = friend_artifact.json()["id"]
    assert friend_artifact.json()["owner_person_id"] == seeded.trusted_id

    denied_delete = await client.delete(
        f"/v1/artifacts/{artifact_a['id']}", headers=friend
    )
    assert denied_delete.status_code == 403
    denied_events = await audit_events(
        seeded.database, action="artifact.delete", decision="denied"
    )
    assert len(denied_events) == 1
    assert denied_events[0].actor_id == seeded.trusted_id

    owner_cannot_delete_friend_artifact = await client.delete(
        f"/v1/artifacts/{friend_artifact_id}", headers=owner
    )
    assert owner_cannot_delete_friend_artifact.status_code == 403

    friend_list = await client.get(
        f"/v1/artifacts?conversation_id={conversation_a}", headers=friend
    )
    assert {item["id"] for item in friend_list.json()} == {
        artifact_a["id"],
        friend_artifact_id,
    }

    friend_delete = await client.delete(
        f"/v1/artifacts/{friend_artifact_id}", headers=friend
    )
    assert friend_delete.status_code == 204
    assert (
        await client.get(f"/v1/artifacts/{friend_artifact_id}", headers=friend)
    ).status_code == 404
    after_delete = await client.get(
        f"/v1/artifacts?conversation_id={conversation_a}", headers=friend
    )
    assert friend_artifact_id not in {item["id"] for item in after_delete.json()}

    # A shared conversation exposes artifacts within that boundary and revocation
    # removes access immediately.
    await _grant(client, seeded, "memory:write", f"person:{seeded.trusted_id}")
    friend_own = await _conversation(client, "friend-secret", title="Friend private")
    await _grant(client, seeded, "memory:write", f"conversation:{friend_own}")
    await _grant(client, seeded, "memory:read", f"conversation:{friend_own}")
    friend_private = await client.post(
        "/v1/artifacts",
        json={
            "conversation_id": friend_own,
            "artifact_type": "text",
            "title": "Friend private artifact",
            "payload": {"content": "private shared content"},
        },
        headers=friend,
    )
    assert friend_private.status_code == 201, friend_private.text
    private_id = friend_private.json()["id"]
    assert (
        await client.get(f"/v1/artifacts/{private_id}", headers=owner)
    ).status_code == 403
    shared = await client.post(
        f"/v1/memory/conversations/{friend_own}/shares",
        json={"access_level": "read", "reason": "share artifacts"},
        headers=friend,
    )
    assert shared.status_code == 201
    shared_view = await client.get(f"/v1/artifacts/{private_id}", headers=owner)
    assert shared_view.status_code == 200
    revoke = await client.post(
        f"/v1/memory/conversations/{friend_own}/shares/{shared.json()['id']}/revoke",
        json={"reason": "done"},
        headers=friend,
    )
    assert revoke.status_code == 200
    assert (
        await client.get(f"/v1/artifacts/{private_id}", headers=owner)
    ).status_code == 403

    friend_grant_events = await audit_events(seeded.database, action="identity.revoke")
    assert friend_grant_events == []
    await client.post(
        f"/v1/people/{seeded.trusted_id}/revoke",
        json={"reason": "revoked"},
        headers=owner,
    )
    assert (
        await client.get(f"/v1/artifacts/{artifact_a['id']}", headers=friend)
    ).status_code == 403


async def test_image_provider_not_configured_is_honest_and_retryable(
    client, seeded
) -> None:
    conversation_id = await _conversation(client)
    response = await _create(
        client,
        conversation_id,
        artifact_type="image",
        title="Generated image",
        payload={"prompt": "a private visual prompt marker", "size": "512x512", "aspect_ratio": "1:1"},
        alt_text="A calm landscape",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "failed"
    assert body["error_code"] == "provider_not_configured"
    assert "IMAGE_PROVIDER_API_KEY" in body["error_message"]
    assert body["content_url"] is None
    assert body["provider"] is None
    assert body["model"] is None
    assert body["alt_text"] == "A calm landscape"
    artifact_id = body["id"]
    assert _stored_files(seeded.settings.artifact_storage_dir) == []

    content = await client.get(
        f"/v1/artifacts/{artifact_id}/content", headers=auth("owner-secret")
    )
    assert content.status_code == 404
    export = await client.get(
        f"/v1/artifacts/{artifact_id}/export", headers=auth("owner-secret")
    )
    assert export.status_code == 200
    assert export.json()["status"] == "failed"
    assert export.json()["content_url"] is None

    retry = await client.post(
        f"/v1/artifacts/{artifact_id}/retry", headers=auth("owner-secret")
    )
    assert retry.status_code == 200
    assert retry.json()["status"] == "failed"
    assert retry.json()["error_code"] == "provider_not_configured"
    assert _stored_files(seeded.settings.artifact_storage_dir) == []

    events = await audit_events(seeded.database, action="artifact.create")
    retry_events = await audit_events(seeded.database, action="artifact.retry")
    assert len(events) == 1 and len(retry_events) == 1
    for event in (*events, *retry_events):
        assert "private visual prompt marker" not in (event.metadata_json or "")
        assert "calm landscape" not in (event.metadata_json or "")


async def test_image_provider_configured_stores_real_bytes_and_enforces_scope(
    client, seeded, monkeypatch
) -> None:
    conversation_id = await _conversation(client)
    await _grant(client, seeded, "memory:read", f"conversation:{conversation_id}")
    fake = FakeImageProvider()
    monkeypatch.setattr(artifacts_module, "get_image_provider", lambda settings: fake)
    prompt = "draw a private marker scene"
    response = await _create(
        client,
        conversation_id,
        artifact_type="image",
        title="Generated chart scene",
        payload={"prompt": prompt, "size": "1024x1024", "aspect_ratio": "1:1"},
        alt_text="Generated description",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    artifact_id = body["id"]
    assert body["status"] == "ready"
    assert body["error_code"] is None
    assert body["provider"] == "fake-image"
    assert body["model"] == "fake-image-model"
    assert body["alt_text"] == "Generated description"
    assert body["content_url"] == f"/v1/artifacts/{artifact_id}/content"
    assert body["payload"]["media_type"] == "image/png"
    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert request.person_id == seeded.owner_id
    assert request.conversation_id == conversation_id
    assert request.prompt == prompt

    stored = _stored_files(seeded.settings.artifact_storage_dir)
    assert len(stored) == 1
    content = await client.get(
        f"/v1/artifacts/{artifact_id}/content", headers=auth("owner-secret")
    )
    assert content.status_code == 200
    assert content.content == PNG_BYTES
    assert content.headers["content-type"] == "image/png"
    assert content.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in content.headers["cache-control"]

    friend_content = await client.get(
        f"/v1/artifacts/{artifact_id}/content", headers=auth("friend-secret")
    )
    assert friend_content.status_code == 200
    for token in ("public-secret",):
        denied = await client.get(
            f"/v1/artifacts/{artifact_id}/content", headers=auth(token)
        )
        assert denied.status_code == 403

    exported = await client.get(
        f"/v1/artifacts/{artifact_id}/export", headers=auth("owner-secret")
    )
    assert exported.status_code == 200
    assert exported.json()["payload"]["media_type"] == "image/png"
    assert str(seeded.settings.artifact_storage_dir) not in exported.text

    create_events = await audit_events(seeded.database, action="artifact.create")
    assert len(create_events) == 1
    assert prompt not in (create_events[0].metadata_json or "")
    assert "Generated description" not in (create_events[0].metadata_json or "")

    deleted = await client.delete(
        f"/v1/artifacts/{artifact_id}", headers=auth("owner-secret")
    )
    assert deleted.status_code == 204
    assert (
        await client.get(
            f"/v1/artifacts/{artifact_id}/content", headers=auth("owner-secret")
        )
    ).status_code == 404


async def test_image_provider_failures_are_terminal_and_redacted(
    client, seeded, monkeypatch
) -> None:
    conversation_id = await _conversation(client)
    cases = [
        (ImageProviderError("provider leaked sk-secret-value123"), "image_provider_error"),
        (ImageModerationError("blocked"), "image_moderation_failed"),
        (RuntimeError("raw sk-secret-value123"), "image_provider_error"),
    ]
    for error, expected_code in cases:
        fake = FakeImageProvider(error=error)
        monkeypatch.setattr(artifacts_module, "get_image_provider", lambda settings, fake=fake: fake)
        response = await _create(
            client,
            conversation_id,
            artifact_type="image",
            title="Failed image",
            payload={"prompt": "fail please"},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["status"] == "failed"
        assert body["error_code"] == expected_code
        assert body["content_url"] is None
        assert "sk-secret-value123" not in response.text
        assert body["provider"] is None
        retry = await client.post(
            f"/v1/artifacts/{body['id']}/retry", headers=auth("owner-secret")
        )
        assert retry.status_code == 200
        assert retry.json()["status"] == "failed"
        assert "sk-secret-value123" not in retry.text
    assert _stored_files(seeded.settings.artifact_storage_dir) == []

    invalid_provider = FakeImageProvider(content=b"not-an-image", media_type="image/png")
    monkeypatch.setattr(
        artifacts_module, "get_image_provider", lambda settings: invalid_provider
    )
    invalid = await _create(
        client,
        conversation_id,
        artifact_type="image",
        title="Invalid image",
        payload={"prompt": "invalid bytes"},
    )
    assert invalid.status_code == 201
    assert invalid.json()["status"] == "failed"
    assert invalid.json()["error_code"] == "image_provider_error"
    assert _stored_files(seeded.settings.artifact_storage_dir) == []


async def test_artifact_audit_storage_and_database_failures_fail_closed(
    client, seeded, monkeypatch
) -> None:
    conversation_id = await _conversation(client)
    existing = (await _create(client, conversation_id, title="Existing")).json()

    async def fail_audit(*args, **kwargs):
        raise AuditUnavailable(
            "The audit service is unavailable; the action was not authorized."
        )

    with monkeypatch.context() as patch:
        patch.setattr(artifacts_module, "add_audit_event", fail_audit)
        blocked_chart = await _create(
            client,
            conversation_id,
            artifact_type="chart",
            title="Blocked chart",
            payload=_chart_payload(),
        )
        assert blocked_chart.status_code == 503
        blocked_export = await client.get(
            f"/v1/artifacts/{existing['id']}/export", headers=auth("owner-secret")
        )
        assert blocked_export.status_code == 503
        blocked_delete = await client.delete(
            f"/v1/artifacts/{existing['id']}", headers=auth("owner-secret")
        )
        assert blocked_delete.status_code == 503

    async with seeded.database.Session() as session:
        count = await session.scalar(select(func.count()).select_from(Artifact))
        stored = await session.get(Artifact, existing["id"])
    assert count == 1
    assert stored is not None and stored.deleted_at is None

    fake = FakeImageProvider()
    monkeypatch.setattr(artifacts_module, "get_image_provider", lambda settings: fake)
    with monkeypatch.context() as patch:
        patch.setattr(artifacts_module, "add_audit_event", fail_audit)
        failed_image = await _create(
            client,
            conversation_id,
            artifact_type="image",
            title="Audit blocked image",
            payload={"prompt": "should not persist"},
        )
        assert failed_image.status_code == 503
    assert _stored_files(seeded.settings.artifact_storage_dir) == []

    def fail_persist(*args, **kwargs):
        raise artifacts_module.ArtifactUnavailable("Image storage is unavailable.")

    with monkeypatch.context() as patch:
        patch.setattr(artifacts_module.ArtifactService, "_persist_image", fail_persist)
        storage_failed = await _create(
            client,
            conversation_id,
            artifact_type="image",
            title="Storage blocked image",
            payload={"prompt": "storage failure"},
        )
        assert storage_failed.status_code == 201
        assert storage_failed.json()["status"] == "failed"
        assert storage_failed.json()["error_code"] == "artifact_storage_unavailable"
        assert storage_failed.json()["content_url"] is None

    async with seeded.database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE artifacts")
    outage_list = await client.get(
        f"/v1/artifacts?conversation_id={conversation_id}", headers=auth("owner-secret")
    )
    outage_get = await client.get(
        f"/v1/artifacts/{existing['id']}", headers=auth("owner-secret")
    )
    outage_create = await _create(client, conversation_id, title="Outage")
    assert outage_list.status_code == 503
    assert outage_get.status_code == 503
    assert outage_create.status_code == 503
    assert "artifacts" not in outage_list.text
    assert "SELECT" not in outage_get.text


async def test_me_and_provider_status_never_expose_secrets(client, seeded) -> None:
    assert (await client.get("/v1/me")).status_code == 401
    assert (await client.get("/v1/providers/status")).status_code == 401

    owner = await client.get("/v1/me", headers=auth("owner-secret"))
    assert owner.status_code == 200
    owner_body = owner.json()
    assert owner_body["person"]["is_owner"] is True
    assert owner_body["person"]["trust_rank"] == 0
    assert owner_body["person"]["subject_id"] == "owner"
    assert "memory:read" in owner_body["person"]["capabilities"]
    assert owner_body["providers"]["chat"]["configured"] is False
    assert owner_body["providers"]["images"]["configured"] is False
    assert owner_body["providers"]["chat"]["model"] is None

    public = await client.get("/v1/me", headers=auth("public-secret"))
    assert public.status_code == 200
    public_body = public.json()
    assert public_body["person"]["is_owner"] is False
    assert public_body["person"]["trust_rank"] == 2
    assert public_body["person"]["capabilities"] == ["chat"]

    configured = seeded.settings.model_copy(
        update={
            "provider_api_key": "chat-key-secret-123",
            "provider_model": "chat-model",
            "image_provider_api_key": "image-key-secret-456",
            "image_provider_model": "image-model",
        }
    )
    from src.api.config import get_settings
    from src.api.main import app

    app.dependency_overrides[get_settings] = lambda: configured
    status_response = await client.get(
        "/v1/providers/status", headers=auth("owner-secret")
    )
    assert status_response.status_code == 200
    status_body = status_response.json()
    assert status_body["chat"] == {
        "configured": True,
        "provider": "openai-compatible",
        "model": "chat-model",
    }
    assert status_body["images"] == {
        "configured": True,
        "provider": "openai-compatible",
        "model": "image-model",
    }
    for secret in ("chat-key-secret-123", "image-key-secret-456"):
        assert secret not in status_response.text
        assert secret not in owner.text
