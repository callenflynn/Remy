from __future__ import annotations

import re

import httpx

from src.connectors.base import (
    ConnectorDeliveryError,
    ConnectorNotConfigured,
)

DISCORD_MESSAGE_LIMIT = 2000
CHANNEL_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class DiscordConnector:
    """Delivery through Discord's REST API with a server-side bot token."""

    name = "discord"

    def __init__(
        self,
        token: str | None,
        *,
        base_url: str = "https://discord.com/api/v10",
        client: httpx.AsyncClient | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._timeout = timeout

    async def send(self, conversation_key: str, text: str) -> None:
        if not self._token:
            raise ConnectorNotConfigured("Discord connector is not configured.")
        channel = conversation_key.strip()
        if not CHANNEL_PATTERN.fullmatch(channel):
            raise ConnectorDeliveryError("Discord channel key is invalid.")
        if not text or not text.strip():
            raise ConnectorDeliveryError("Discord message text is empty.")
        if len(text) > DISCORD_MESSAGE_LIMIT:
            raise ConnectorDeliveryError("Discord message exceeds the 2000 character limit.")

        headers = {"Authorization": f"Bot {self._token}"}
        payload = {"content": text, "allowed_mentions": {"parse": []}}
        try:
            if self._client is not None:
                response = await self._client.post(
                    f"{self._base_url}/channels/{channel}/messages",
                    headers=headers,
                    json=payload,
                    timeout=self._timeout,
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(
                        f"{self._base_url}/channels/{channel}/messages",
                        headers=headers,
                        json=payload,
                    )
        except httpx.HTTPError as exc:
            raise ConnectorDeliveryError("Discord delivery failed.") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise ConnectorDeliveryError("Discord delivery failed.")
