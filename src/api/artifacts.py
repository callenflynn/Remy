"""Scoped, validated, persistent conversation artifacts.

Every artifact is owned by an authenticated person and bound to one
conversation. Reads and exports require conversation read access; creates,
retries, and deletes require conversation write access and, for destructive
operations, artifact ownership. Images are only marked ready after a real
provider result is stored.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.approvals import _reject_secret_string
from src.api.audit import AuditUnavailable, add_audit_event, record_audit
from src.api.charts import ChartValidationError, validate_chart_spec, validate_table_spec
from src.api.config import Settings
from src.api.errors import InvalidRequest
from src.api.models import Artifact, Conversation, Message, new_id, utc_now
from src.api.policy import (
    PolicyDenied,
    PolicyUnavailable,
    authorize_memory_read,
    authorize_memory_write,
)
from src.api.schemas import ArtifactCreate
from src.api.security import Principal
from src.gateway.image_provider import (
    ImageGenerationRequest,
    ImageModerationError,
    ImageProviderError,
    ImageProviderNotConfigured,
    detect_image_media_type,
    get_image_provider,
)

ARTIFACT_TYPES = frozenset({"chart", "table", "image", "code", "file", "text", "markdown"})
MAX_TEXT_LENGTH = 100_000
MAX_PAYLOAD_BYTES = 250_000
SAFE_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_MEDIA_TYPE = re.compile(r"^[a-z0-9][a-z0-9.+-]{0,63}/[a-z0-9][a-z0-9.+-]{0,63}$")
SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
SAFE_PROVENANCE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
SAFE_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EXECUTABLE_PATTERN = re.compile(
    r"(?i)<\s*/?\s*(script|iframe|object|embed|svg|math|style|link|meta|form)\b"
    r"|javascript\s*:|vbscript\s*:|data\s*:\s*text/html"
    r"|on(?:load|error|click|mouseover|focus)\s*=|<\?php"
)
IMAGE_SIZES = frozenset({"256x256", "512x512", "1024x1024", "1024x1536", "1536x1024"})
ASPECT_RATIOS = frozenset({"1:1", "3:2", "2:3", "16:9", "9:16", "4:3", "3:4"})
IMAGE_PROVIDER_NOT_CONFIGURED_MESSAGE = (
    "Set IMAGE_PROVIDER_API_KEY and IMAGE_PROVIDER_MODEL before generating images."
)


class ArtifactNotFound(LookupError):
    """Raised when a requested artifact does not exist or is deleted."""


class ArtifactUnavailable(RuntimeError):
    """Raised when artifact storage or audit is unavailable."""


@dataclass(frozen=True)
class PreparedArtifact:
    conversation_id: str
    artifact_type: str
    title: str
    payload: dict[str, Any]
    provenance: str
    source_message_id: str | None
    alt_text: str | None


def _reject_secrets(value: str, message: str) -> None:
    try:
        _reject_secret_string(value)
    except InvalidRequest as exc:
        raise InvalidRequest(message) from exc


def _clean_title(title: Any) -> str:
    if not isinstance(title, str):
        raise InvalidRequest("Artifact title must be a string.")
    cleaned = title.strip()
    if not 1 <= len(cleaned) <= 200:
        raise InvalidRequest("Artifact title must be between 1 and 200 characters.")
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise InvalidRequest("Artifact title contains control characters.")
    if "<" in cleaned or ">" in cleaned:
        raise InvalidRequest("Artifact title contains unsupported markup characters.")
    _reject_secrets(cleaned, "Artifact fields must not contain secrets or bearer tokens.")
    lowered = cleaned.lower()
    if any(token in lowered for token in ("javascript:", "vbscript:", "data:", "://")):
        raise InvalidRequest("Artifact title contains a dangerous value.")
    return cleaned


def _clean_provenance(provenance: Any) -> str:
    if not isinstance(provenance, str) or not SAFE_PROVENANCE.match(provenance):
        raise InvalidRequest("Artifact provenance is invalid.")
    return provenance


def _clean_alt_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidRequest("Image alt text must be a string.")
    cleaned = value.strip()
    if len(cleaned) > 500:
        raise InvalidRequest("Image alt text exceeds 500 characters.")
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise InvalidRequest("Image alt text contains control characters.")
    if cleaned:
        _reject_secrets(cleaned, "Artifact fields must not contain secrets or bearer tokens.")
    return cleaned or None


def _validate_executable_content(content: str) -> None:
    if EXECUTABLE_PATTERN.search(content):
        raise InvalidRequest(
            "Artifact content must not contain executable HTML, script, or CSS."
        )


def _validate_text_payload(artifact_type: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"content", "language"} if artifact_type == "code" else {"content"}
    if set(payload) - allowed:
        raise InvalidRequest("Artifact payload contains unsupported fields.")
    content = payload.get("content")
    if not isinstance(content, str) or not 1 <= len(content.strip()) <= MAX_TEXT_LENGTH:
        raise InvalidRequest(
            f"Artifact content must be between 1 and {MAX_TEXT_LENGTH} characters."
        )
    if any(ord(char) < 32 and char not in "\n\t" for char in content):
        raise InvalidRequest("Artifact content contains control characters.")
    _reject_secrets(content, "Artifact fields must not contain secrets or bearer tokens.")
    _validate_executable_content(content)
    normalized: dict[str, Any] = {"content": content}
    if artifact_type == "code" and payload.get("language") is not None:
        language = payload["language"]
        if not isinstance(language, str) or not re.match(r"^[A-Za-z0-9+#.-]{1,24}$", language):
            raise InvalidRequest("Code language must be a short identifier.")
        normalized["language"] = language
    return normalized


def _validate_file_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    if set(payload) - {"filename", "media_type", "content"}:
        raise InvalidRequest("Artifact payload contains unsupported fields.")
    filename = payload.get("filename")
    if (
        not isinstance(filename, str)
        or not SAFE_FILENAME.match(filename)
        or ".." in filename
    ):
        raise InvalidRequest("File name must be a safe base name.")
    media_type = payload.get("media_type")
    if not isinstance(media_type, str) or not SAFE_MEDIA_TYPE.match(media_type):
        raise InvalidRequest("File media type is invalid.")
    content = payload.get("content")
    if not isinstance(content, str) or len(content) > MAX_TEXT_LENGTH:
        raise InvalidRequest(
            f"File content must be text up to {MAX_TEXT_LENGTH} characters."
        )
    if any(ord(char) < 32 and char not in "\n\t" for char in content):
        raise InvalidRequest("File content contains control characters.")
    _reject_secrets(content, "Artifact fields must not contain secrets or bearer tokens.")
    _validate_executable_content(content)
    return {"filename": filename, "media_type": media_type, "content": content}


def _validate_image_payload(payload: Mapping[str, Any], alt_text: str | None) -> tuple[dict[str, Any], str]:
    if set(payload) - {
        "prompt",
        "size",
        "aspect_ratio",
        "model",
        "reference_inputs",
        "alt_text",
    }:
        raise InvalidRequest("Image payload contains unsupported fields.")
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 2000:
        raise InvalidRequest("Image prompt must be between 1 and 2000 characters.")
    if any(ord(char) < 32 and char not in "\n\t" for char in prompt):
        raise InvalidRequest("Image prompt contains control characters.")
    _reject_secrets(prompt, "Artifact fields must not contain secrets or bearer tokens.")
    size = payload.get("size", "1024x1024")
    if not isinstance(size, str) or size not in IMAGE_SIZES:
        raise InvalidRequest("Image size is not supported.")
    aspect_ratio = payload.get("aspect_ratio", "1:1")
    if not isinstance(aspect_ratio, str) or aspect_ratio not in ASPECT_RATIOS:
        raise InvalidRequest("Image aspect ratio is not supported.")
    model = payload.get("model")
    if model is not None:
        if not isinstance(model, str) or not SAFE_TOKEN.match(model):
            raise InvalidRequest("Image model identifier is invalid.")
        _reject_secrets(model, "Artifact fields must not contain secrets or bearer tokens.")
    references_raw = payload.get("reference_inputs", [])
    if references_raw is None:
        references_raw = []
    if not isinstance(references_raw, list) or len(references_raw) > 4:
        raise InvalidRequest("Image reference inputs must be a list of up to 4 items.")
    references: list[str] = []
    for reference in references_raw:
        if not isinstance(reference, str) or not 1 <= len(reference) <= 500:
            raise InvalidRequest("Image reference input is invalid.")
        if any(ord(char) < 33 or ord(char) == 127 for char in reference):
            raise InvalidRequest("Image reference input is invalid.")
        lowered = reference.lower()
        if lowered.startswith(("javascript:", "vbscript:", "data:", "file:")):
            raise InvalidRequest("Image reference input uses a dangerous scheme.")
        if "://" in lowered and not lowered.startswith("https://"):
            raise InvalidRequest("Image reference inputs must use https.")
        _reject_secrets(reference, "Artifact fields must not contain secrets or bearer tokens.")
        references.append(reference)
    payload_alt = _clean_alt_text(payload.get("alt_text"))
    chosen_alt = alt_text or payload_alt
    if chosen_alt is not None and len(chosen_alt) > 500:
        raise InvalidRequest("Image alt text exceeds 500 characters.")
    alt = chosen_alt or "Generated image"
    _reject_secrets(alt, "Artifact fields must not contain secrets or bearer tokens.")
    normalized = {
        "prompt": prompt,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "size": size,
        "aspect_ratio": aspect_ratio,
        "model": model,
        "reference_inputs": references,
    }
    return normalized, alt


def _validate_payload(
    artifact_type: str, payload: Mapping[str, Any], alt_text: str | None
) -> tuple[dict[str, Any], str | None]:
    if not isinstance(payload, Mapping):
        raise InvalidRequest("Artifact payload must be an object.")
    if artifact_type == "chart":
        try:
            return validate_chart_spec(payload), None
        except ChartValidationError as exc:
            raise InvalidRequest(str(exc)) from exc
    if artifact_type == "table":
        try:
            return validate_table_spec(payload), None
        except ChartValidationError as exc:
            raise InvalidRequest(str(exc)) from exc
    if artifact_type in {"text", "markdown", "code"}:
        return _validate_text_payload(artifact_type, payload), None
    if artifact_type == "file":
        return _validate_file_payload(payload), None
    if artifact_type == "image":
        normalized_image, resolved_alt = _validate_image_payload(payload, alt_text)
        return normalized_image, resolved_alt
    raise InvalidRequest("Unsupported artifact type.")


def _payload_json(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise InvalidRequest("Artifact payload is too large.")
    return encoded


def _payload_dict(artifact: Artifact) -> dict[str, Any]:
    try:
        parsed = json.loads(artifact.payload_json or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def artifact_to_dict(artifact: Artifact) -> dict[str, Any]:
    content_url = (
        f"/v1/artifacts/{artifact.id}/content"
        if artifact.artifact_type == "image"
        and artifact.status == "ready"
        and artifact.storage_ref
        else None
    )
    return {
        "id": artifact.id,
        "owner_person_id": artifact.owner_person_id,
        "conversation_id": artifact.conversation_id,
        "source_message_id": artifact.source_message_id,
        "artifact_type": artifact.artifact_type,
        "title": artifact.title,
        "payload": _payload_dict(artifact),
        "provenance": artifact.provenance,
        "status": artifact.status,
        "error_code": artifact.error_code,
        "error_message": artifact.error_message,
        "provider": artifact.provider,
        "model": artifact.model,
        "alt_text": artifact.alt_text,
        "content_url": content_url,
        "created_at": artifact.created_at.isoformat(),
        "updated_at": artifact.updated_at.isoformat(),
    }


def _audit_metadata(artifact: Artifact, actor_person_id: str) -> dict[str, Any]:
    return {
        "artifact_id": artifact.id,
        "conversation_id": artifact.conversation_id,
        "owner_person_id": artifact.owner_person_id,
        "actor_person_id": actor_person_id,
        "artifact_type": artifact.artifact_type,
        "status": artifact.status,
        "error_code": artifact.error_code,
        "provider": artifact.provider,
        "model": artifact.model,
        "payload_sha256": hashlib.sha256(
            (artifact.payload_json or "").encode("utf-8")
        ).hexdigest(),
        "title_sha256": hashlib.sha256(artifact.title.encode("utf-8")).hexdigest(),
    }


class ArtifactService:
    async def _load_active_conversation(
        self, session: AsyncSession, conversation_id: str
    ) -> Conversation:
        try:
            result = await session.execute(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.deleted_at.is_(None),
                )
            )
            conversation = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc
        if conversation is None:
            raise ArtifactNotFound("Conversation was not found.")
        return conversation

    async def _validate_source_message(
        self, session: AsyncSession, conversation_id: str, message_id: str
    ) -> None:
        try:
            result = await session.execute(
                select(Message.id).where(
                    Message.id == message_id,
                    Message.conversation_id == conversation_id,
                    Message.deleted_at.is_(None),
                )
            )
            found = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc
        if found is None:
            raise InvalidRequest("Source message was not found in this conversation.")

    async def _artifact_scope(
        self, session: AsyncSession, artifact_id: str
    ) -> tuple[str, str]:
        try:
            result = await session.execute(
                select(Artifact.conversation_id, Artifact.owner_person_id).where(
                    Artifact.id == artifact_id,
                    Artifact.deleted_at.is_(None),
                )
            )
            row = result.first()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc
        if row is None:
            raise ArtifactNotFound("Artifact was not found.")
        return row[0], row[1]

    async def _load_artifact(self, session: AsyncSession, artifact_id: str) -> Artifact:
        try:
            result = await session.execute(
                select(Artifact).where(
                    Artifact.id == artifact_id,
                    Artifact.deleted_at.is_(None),
                )
            )
            artifact = result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc
        if artifact is None:
            raise ArtifactNotFound("Artifact was not found.")
        return artifact

    def _validated_payload_or_400(
        self, artifact_type: str, payload: Mapping[str, Any], alt_text: str | None
    ) -> tuple[dict[str, Any], str | None]:
        normalized, resolved_alt = _validate_payload(artifact_type, payload, alt_text)
        _payload_json(normalized)
        return normalized, resolved_alt

    async def prepare_create(
        self, session: AsyncSession, principal: Principal, request: ArtifactCreate
    ) -> PreparedArtifact:
        if request.artifact_type not in ARTIFACT_TYPES:
            raise InvalidRequest("Unsupported artifact type.")
        await authorize_memory_write(
            session,
            principal,
            conversation_id=request.conversation_id,
            action="artifact.create.authorize",
        )
        await self._load_active_conversation(session, request.conversation_id)
        title = _clean_title(request.title)
        provenance = _clean_provenance(request.provenance)
        alt_text = _clean_alt_text(request.alt_text)
        if request.source_message_id is not None:
            await self._validate_source_message(
                session, request.conversation_id, request.source_message_id
            )
        normalized, resolved_alt = self._validated_payload_or_400(
            request.artifact_type, request.payload, alt_text
        )
        return PreparedArtifact(
            conversation_id=request.conversation_id,
            artifact_type=request.artifact_type,
            title=title,
            payload=normalized,
            provenance=provenance,
            source_message_id=request.source_message_id,
            alt_text=resolved_alt,
        )

    async def create_artifact(
        self,
        session: AsyncSession,
        principal: Principal,
        request: ArtifactCreate,
        settings: Settings,
        *,
        artifact_id: str | None = None,
    ) -> Artifact:
        prepared = await self.prepare_create(session, principal, request)
        return await self.create_prepared(
            session,
            principal,
            prepared,
            settings,
            artifact_id=artifact_id,
        )

    async def create_prepared(
        self,
        session: AsyncSession,
        principal: Principal,
        prepared: PreparedArtifact,
        settings: Settings,
        *,
        artifact_id: str | None = None,
    ) -> Artifact:
        now = utc_now()
        is_image = prepared.artifact_type == "image"
        artifact = Artifact(
            id=artifact_id or new_id(),
            owner_person_id=principal.person_id,
            conversation_id=prepared.conversation_id,
            source_message_id=prepared.source_message_id,
            artifact_type=prepared.artifact_type,
            title=prepared.title,
            payload_json=_payload_json(prepared.payload),
            provenance=prepared.provenance,
            status="pending" if is_image else "ready",
            alt_text=prepared.alt_text if is_image else None,
            created_at=now,
            updated_at=now,
        )
        session.add(artifact)
        if not is_image:
            return await self._commit_artifact(
                session,
                principal,
                artifact,
                action="artifact.create",
                reason="Authorized artifact creation.",
            )
        await self._flush_artifact(session, artifact)
        return await self._generate_image(
            session,
            principal,
            artifact,
            settings,
            action="artifact.create",
            reason="Authorized image artifact request.",
        )

    async def _flush_artifact(self, session: AsyncSession, artifact: Artifact) -> None:
        try:
            await session.flush()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc

    async def _commit_artifact(
        self,
        session: AsyncSession,
        principal: Principal,
        artifact: Artifact,
        *,
        action: str,
        reason: str,
        remove_storage_ref: str | None = None,
        settings: Settings | None = None,
    ) -> Artifact:
        artifact.updated_at = utc_now()
        if artifact.status == "ready":
            final_reason = f"{reason} Artifact is ready."
        else:
            final_reason = (
                f"{reason} Artifact failed with status {artifact.error_code or 'failed'}."
            )
        try:
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action=action,
                decision="allowed",
                resource=f"artifact:{artifact.id}",
                reason=final_reason,
                metadata=_audit_metadata(artifact, principal.person_id),
            )
            await session.commit()
            await session.refresh(artifact)
        except AuditUnavailable:
            await session.rollback()
            if remove_storage_ref and settings is not None:
                self._remove_stored(settings, remove_storage_ref)
            raise
        except SQLAlchemyError as exc:
            await session.rollback()
            if remove_storage_ref and settings is not None:
                self._remove_stored(settings, remove_storage_ref)
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc
        return artifact

    async def _generate_image(
        self,
        session: AsyncSession,
        principal: Principal,
        artifact: Artifact,
        settings: Settings,
        *,
        action: str,
        reason: str,
    ) -> Artifact:
        payload = _payload_dict(artifact)
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt:
            artifact.status = "failed"
            artifact.error_code = "invalid_artifact_request"
            artifact.error_message = "The image request cannot be retried."
            return await self._commit_artifact(
                session,
                principal,
                artifact,
                action=action,
                reason=reason,
                settings=settings,
            )
        size = payload.get("size") if isinstance(payload.get("size"), str) else "1024x1024"
        aspect_ratio = (
            payload.get("aspect_ratio")
            if isinstance(payload.get("aspect_ratio"), str)
            else "1:1"
        )
        model = payload.get("model") if isinstance(payload.get("model"), str) else None
        references = tuple(
            item for item in payload.get("reference_inputs", []) if isinstance(item, str)
        )
        provider = get_image_provider(settings)
        stored_ref: str | None = None
        try:
            result = await provider.generate(
                ImageGenerationRequest(
                    prompt=prompt,
                    size=size,
                    aspect_ratio=aspect_ratio,
                    model=model,
                    reference_inputs=references,
                    person_id=principal.person_id,
                    conversation_id=artifact.conversation_id,
                )
            )
        except ImageProviderNotConfigured:
            artifact.status = "failed"
            artifact.error_code = "provider_not_configured"
            artifact.error_message = IMAGE_PROVIDER_NOT_CONFIGURED_MESSAGE
            artifact.provider = None
            artifact.model = None
            artifact.storage_ref = None
        except ImageModerationError:
            artifact.status = "failed"
            artifact.error_code = "image_moderation_failed"
            artifact.error_message = "The image request was rejected by provider moderation."
            artifact.storage_ref = None
        except ImageProviderError:
            artifact.status = "failed"
            artifact.error_code = "image_provider_error"
            artifact.error_message = "The image provider did not complete the request."
            artifact.storage_ref = None
        except Exception:  # noqa: BLE001 - provider failures must be redacted
            artifact.status = "failed"
            artifact.error_code = "image_provider_error"
            artifact.error_message = "The image provider did not complete the request."
            artifact.storage_ref = None
        else:
            if (
                not result.content
                or len(result.content) > 10 * 1024 * 1024
                or detect_image_media_type(result.content) != result.media_type
            ):
                artifact.status = "failed"
                artifact.error_code = "image_provider_error"
                artifact.error_message = "The image provider returned an invalid image."
                artifact.storage_ref = None
            else:
                try:
                    stored_ref = self._persist_image(
                        settings,
                        principal.person_id,
                        artifact.conversation_id,
                        artifact.id,
                        result.content,
                        result.media_type,
                    )
                except ArtifactUnavailable:
                    artifact.status = "failed"
                    artifact.error_code = "artifact_storage_unavailable"
                    artifact.error_message = "Image storage is unavailable."
                    artifact.storage_ref = None
                else:
                    artifact.status = "ready"
                    artifact.storage_ref = stored_ref
                    artifact.provider = result.provider
                    artifact.model = result.model
                    artifact.error_code = None
                    artifact.error_message = None
                    payload["media_type"] = result.media_type
                    artifact.payload_json = _payload_json(payload)
        return await self._commit_artifact(
            session,
            principal,
            artifact,
            action=action,
            reason=reason,
            remove_storage_ref=stored_ref,
            settings=settings,
        )

    def _storage_base(self, settings: Settings) -> Path:
        return Path(settings.artifact_storage_dir).resolve()

    def _persist_image(
        self,
        settings: Settings,
        person_id: str,
        conversation_id: str,
        artifact_id: str,
        content: bytes,
        media_type: str,
    ) -> str:
        if not (
            SAFE_PATH_SEGMENT.match(person_id)
            and SAFE_PATH_SEGMENT.match(conversation_id)
            and SAFE_PATH_SEGMENT.match(artifact_id.replace("-", ""))
        ):
            raise ArtifactUnavailable("Image storage is unavailable.")
        extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(
            media_type
        )
        if extension is None or not content or len(content) > 10 * 1024 * 1024:
            raise ArtifactUnavailable("Image storage is unavailable.")
        base = self._storage_base(settings)
        target = (base / person_id / conversation_id / f"{artifact_id}.{extension}").resolve()
        if not target.is_relative_to(base):
            raise ArtifactUnavailable("Image storage is unavailable.")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        except OSError as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise ArtifactUnavailable("Image storage is unavailable.") from exc
        return f"{person_id}/{conversation_id}/{artifact_id}.{extension}"

    def _remove_stored(self, settings: Settings, storage_ref: str) -> None:
        try:
            base = self._storage_base(settings)
            target = (base / storage_ref).resolve()
            if target.is_relative_to(base):
                target.unlink(missing_ok=True)
        except OSError:
            return

    async def _read_stored_image(
        self, settings: Settings, artifact: Artifact
    ) -> tuple[bytes, str]:
        if artifact.artifact_type != "image" or artifact.status != "ready" or not artifact.storage_ref:
            raise ArtifactNotFound("Artifact content is unavailable.")
        base = self._storage_base(settings)
        target = (base / artifact.storage_ref).resolve()
        if not target.is_relative_to(base):
            raise ArtifactNotFound("Artifact content is unavailable.")
        try:
            content = target.read_bytes()
        except OSError as exc:
            raise ArtifactNotFound("Artifact content is unavailable.") from exc
        payload = _payload_dict(artifact)
        media_type = payload.get("media_type")
        if not isinstance(media_type, str) or not SAFE_MEDIA_TYPE.match(media_type):
            detected = detect_image_media_type(content)
            if detected is None:
                raise ArtifactNotFound("Artifact content is unavailable.")
            media_type = detected
        return content, media_type

    async def get_artifact(
        self, session: AsyncSession, principal: Principal, artifact_id: str
    ) -> Artifact:
        conversation_id, _ = await self._artifact_scope(session, artifact_id)
        await authorize_memory_read(
            session, principal, conversation_id, action="artifact.read.authorize"
        )
        return await self._load_artifact(session, artifact_id)

    async def list_artifacts(
        self,
        session: AsyncSession,
        principal: Principal,
        conversation_id: str,
        *,
        limit: int = 100,
    ) -> list[Artifact]:
        await authorize_memory_read(
            session, principal, conversation_id, action="artifact.list.authorize"
        )
        await self._load_active_conversation(session, conversation_id)
        try:
            result = await session.execute(
                select(Artifact)
                .where(
                    Artifact.conversation_id == conversation_id,
                    Artifact.deleted_at.is_(None),
                )
                .order_by(Artifact.created_at.desc(), Artifact.id.desc())
                .limit(limit)
            )
            return list(result.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc

    async def export_artifact(
        self, session: AsyncSession, principal: Principal, artifact_id: str
    ) -> dict[str, Any]:
        conversation_id, _ = await self._artifact_scope(session, artifact_id)
        await authorize_memory_read(
            session, principal, conversation_id, action="artifact.export.authorize"
        )
        artifact = await self._load_artifact(session, artifact_id)
        exported_at = utc_now()
        try:
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="artifact.export",
                decision="allowed",
                resource=f"artifact:{artifact.id}",
                reason="Authorized artifact export.",
                metadata=_audit_metadata(artifact, principal.person_id),
            )
            await session.commit()
            await session.refresh(artifact)
        except AuditUnavailable:
            await session.rollback()
            raise
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc
        exported = artifact_to_dict(artifact)
        exported["exported_at"] = exported_at.isoformat()
        return exported

    async def read_content(
        self,
        session: AsyncSession,
        principal: Principal,
        artifact_id: str,
        settings: Settings,
    ) -> tuple[bytes, str]:
        conversation_id, _ = await self._artifact_scope(session, artifact_id)
        await authorize_memory_read(
            session, principal, conversation_id, action="artifact.content.authorize"
        )
        artifact = await self._load_artifact(session, artifact_id)
        return await self._read_stored_image(settings, artifact)

    async def _deny_owner_mutation(
        self,
        session: AsyncSession,
        principal: Principal,
        artifact: Artifact,
        *,
        action: str,
        message: str,
    ) -> None:
        try:
            await record_audit(
                session,
                actor_id=principal.person_id,
                action=action,
                decision="denied",
                resource=f"artifact:{artifact.id}",
                reason=message,
                metadata={
                    "artifact_id": artifact.id,
                    "conversation_id": artifact.conversation_id,
                    "owner_person_id": artifact.owner_person_id,
                    "actor_person_id": principal.person_id,
                },
            )
        except AuditUnavailable as exc:
            raise PolicyUnavailable(str(exc)) from exc
        raise PolicyDenied(message)

    async def delete_artifact(
        self, session: AsyncSession, principal: Principal, artifact_id: str
    ) -> None:
        conversation_id, _ = await self._artifact_scope(session, artifact_id)
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            action="artifact.delete.authorize",
        )
        artifact = await self._load_artifact(session, artifact_id)
        if artifact.owner_person_id != principal.person_id:
            await self._deny_owner_mutation(
                session,
                principal,
                artifact,
                action="artifact.delete",
                message="Only the artifact owner can delete this artifact.",
            )
        now = utc_now()
        artifact.deleted_at = now
        artifact.updated_at = now
        try:
            await add_audit_event(
                session,
                actor_id=principal.person_id,
                action="artifact.delete",
                decision="allowed",
                resource=f"artifact:{artifact.id}",
                reason="Authorized artifact deletion.",
                metadata=_audit_metadata(artifact, principal.person_id),
            )
            await session.commit()
        except AuditUnavailable:
            await session.rollback()
            raise
        except SQLAlchemyError as exc:
            await session.rollback()
            raise ArtifactUnavailable("Artifact storage is unavailable.") from exc

    async def retry_artifact(
        self,
        session: AsyncSession,
        principal: Principal,
        artifact_id: str,
        settings: Settings,
    ) -> Artifact:
        conversation_id, _ = await self._artifact_scope(session, artifact_id)
        await authorize_memory_write(
            session,
            principal,
            conversation_id=conversation_id,
            action="artifact.retry.authorize",
        )
        artifact = await self._load_artifact(session, artifact_id)
        if artifact.owner_person_id != principal.person_id:
            await self._deny_owner_mutation(
                session,
                principal,
                artifact,
                action="artifact.retry",
                message="Only the artifact owner can retry this artifact.",
            )
        if artifact.artifact_type != "image":
            raise InvalidRequest("Only failed image artifacts can be retried.")
        if artifact.status != "failed":
            raise InvalidRequest("Only failed image artifacts can be retried.")
        artifact.status = "pending"
        artifact.error_code = None
        artifact.error_message = None
        artifact.storage_ref = None
        artifact.updated_at = utc_now()
        await self._flush_artifact(session, artifact)
        return await self._generate_image(
            session,
            principal,
            artifact,
            settings,
            action="artifact.retry",
            reason="Authorized image artifact retry.",
        )
