"""Server-side image generation provider boundary.

Provider credentials never leave the server. When the provider is not
configured the service raises a stable provider_not_configured error instead of
fabricating an image or completed artifact.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Protocol

from openai import AsyncOpenAI

from src.api.config import Settings

MAX_IMAGE_BYTES = 10 * 1024 * 1024


class ImageProviderNotConfigured(RuntimeError):
    """Raised when no image provider credentials are configured."""


class ImageProviderError(RuntimeError):
    """Raised for redacted provider failures."""


class ImageModerationError(ImageProviderError):
    """Raised when the provider rejects a request for moderation reasons."""


@dataclass(frozen=True)
class ImageGenerationRequest:
    prompt: str
    size: str = "1024x1024"
    aspect_ratio: str = "1:1"
    model: str | None = None
    reference_inputs: tuple[str, ...] = ()
    person_id: str = ""
    conversation_id: str = ""


@dataclass(frozen=True)
class ImageGenerationResult:
    content: bytes
    media_type: str
    provider: str
    model: str


class ImageProvider(Protocol):
    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult: ...


def image_provider_status(settings: Settings) -> dict[str, object]:
    configured = bool(settings.image_provider_api_key and settings.image_provider_model)
    return {
        "configured": configured,
        "provider": "openai-compatible" if configured else None,
        "model": settings.image_provider_model if configured else None,
    }


def detect_image_media_type(content: bytes) -> str | None:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


class OpenAICompatibleImageProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        if not self.settings.image_provider_api_key or not self.settings.image_provider_model:
            raise ImageProviderNotConfigured(
                "Set IMAGE_PROVIDER_API_KEY and IMAGE_PROVIDER_MODEL before generating images."
            )
        if request.reference_inputs:
            raise ImageProviderError(
                "The configured image provider does not support reference inputs."
            )
        configured_model = self.settings.image_provider_model
        if request.model and request.model != configured_model:
            raise ImageProviderError("The requested image model is not configured.")
        model = request.model or configured_model
        client = AsyncOpenAI(
            api_key=self.settings.image_provider_api_key,
            base_url=self.settings.image_provider_base_url or self.settings.provider_base_url,
            timeout=self.settings.image_provider_timeout_seconds,
        )
        try:
            response = await client.images.generate(
                model=model,
                prompt=request.prompt,
                size=request.size,
                response_format="b64_json",
                n=1,
            )
        except Exception as exc:
            detail = str(exc).lower()
            if any(
                token in detail
                for token in ("moderation", "content policy", "safety", "content_policy")
            ):
                raise ImageModerationError(
                    "The image request was rejected by provider moderation."
                ) from exc
            raise ImageProviderError(
                "The image provider did not complete the request."
            ) from exc
        try:
            data = response.data[0] if response.data else None
            raw = getattr(data, "b64_json", None) if data is not None else None
            if not isinstance(raw, str) or not raw:
                raise ImageProviderError("The image provider returned no image data.")
            content = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ImageProviderError("The image provider returned invalid image data.") from exc
        media_type = detect_image_media_type(content)
        if media_type is None or not content or len(content) > MAX_IMAGE_BYTES:
            raise ImageProviderError("The image provider returned an invalid image.")
        return ImageGenerationResult(
            content=content,
            media_type=media_type,
            provider="openai-compatible",
            model=model,
        )


def get_image_provider(settings: Settings) -> ImageProvider:
    return OpenAICompatibleImageProvider(settings)
