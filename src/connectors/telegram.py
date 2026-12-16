from __future__ import annotations

import re

import httpx

from src.connectors.base import (
    ConnectorDeliveryError,
    ConnectorNotConfigured,
)

TELEGRAM_MESSAGE_LIMIT = 4096
CHAT_ID_PATTERN = re.compile(r"^-?[A-Za-z0-9_@.-]{1,128}$")


class TelegramConnector:
    """Delivery through Telegram's Bot API with a server-side bot token."""

    name = "telegram"

    def __init__(
        self,
        token: str | None,
        *,
        base_url: str = "https://api.telegram.org",
        client: httpx.AsyncClient | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._timeout = timeout

    async def send(self, conversation_key: str, text: str) -> None:
        if not self._token:
            raise ConnectorNotConfigured("Telegram connector is not configured.")
        chat_id = conversation_key.strip()
        if not CHAT_ID_PATTERN.fullmatch(chat_id):
            raise ConnectorDeliveryError("Telegram chat key is invalid.")
        if not text or not text.strip():
            raise ConnectorDeliveryError("Telegram message text is empty.")
        if len(text) > TELEGRAM_MESSAGE_LIMIT:
            raise ConnectorDeliveryError("Telegram message exceeds the 4096 character limit.")

        url = f"{self._base_url}/bot{self._token}/sendMessage"
        payload = {"chat_id": chat_id, "text": text}
        try:
            if self._client is not None:
                response = await self._client.post(
                    url, json=payload, timeout=self._timeout
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise ConnectorDeliveryError("Telegram delivery failed.") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise ConnectorDeliveryError("Telegram delivery failed.")
        try:
            body = response.json()
        except ValueError as exc:
            raise ConnectorDeliveryError("Telegram delivery failed.") from exc
        if not isinstance(body, dict) or body.get("ok") is not True:
            raise ConnectorDeliveryError("Telegram delivery failed.")
