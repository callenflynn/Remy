from collections.abc import AsyncIterator

from openai import AsyncOpenAI

from src.api.config import Settings
from src.api.schemas import ChatMessage


class ProviderNotConfigured(RuntimeError):
    pass


def chat_provider_status(settings: Settings) -> dict[str, object]:
    configured = bool(
        settings.hermes_enabled
        and settings.provider_api_key
        and settings.provider_model
    )
    return {
        "configured": configured,
        "provider": "hermes" if configured else None,
        "model": settings.provider_model if configured else None,
    }


class OpenAICompatibleGateway:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str]:
        if not self.settings.provider_api_key or not self.settings.provider_model:
            raise ProviderNotConfigured(
                "Set PROVIDER_API_KEY and PROVIDER_MODEL before starting a chat."
            )

        client = AsyncOpenAI(
            api_key=self.settings.provider_api_key,
            base_url=self.settings.provider_base_url,
        )
        response = await client.chat.completions.create(
            model=self.settings.provider_model,
            messages=[message.model_dump() for message in messages],
            stream=True,
        )
        async for chunk in response:
            text = chunk.choices[0].delta.content
            if text:
                yield text
