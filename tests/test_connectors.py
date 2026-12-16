from __future__ import annotations

import json

import httpx
import pytest

from src.api.config import Settings
from src.connectors.base import ConnectorDeliveryError, ConnectorNotConfigured
from src.connectors.discord import DiscordConnector
from src.connectors.status import connector_status
from src.connectors.telegram import TelegramConnector


async def test_discord_connector_sends_with_server_side_token() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "message-1"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    connector = DiscordConnector(
        "discord-secret-token",
        base_url="https://discord.test/api/v10",
        client=client,
    )
    await connector.send("123456789", "hello discord")
    await client.aclose()
    assert captured["url"] == "https://discord.test/api/v10/channels/123456789/messages"
    assert captured["authorization"] == "Bot discord-secret-token"
    assert captured["body"] == {
        "content": "hello discord",
        "allowed_mentions": {"parse": []},
    }


async def test_telegram_connector_sends_with_server_side_token() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    connector = TelegramConnector(
        "telegram-secret-token",
        base_url="https://telegram.test",
        client=client,
    )
    await connector.send("-10012345", "hello telegram")
    await client.aclose()
    assert captured["url"] == "https://telegram.test/bottelegram-secret-token/sendMessage"
    assert captured["body"] == {"chat_id": "-10012345", "text": "hello telegram"}


async def test_connectors_fail_closed_without_credentials_and_redact_errors() -> None:
    with pytest.raises(ConnectorNotConfigured):
        await DiscordConnector(None).send("123", "hello")
    with pytest.raises(ConnectorNotConfigured):
        await TelegramConnector(None).send("123", "hello")

    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "token rejected"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(failing_handler))
    discord = DiscordConnector("discord-secret-token", client=client)
    telegram = TelegramConnector("telegram-secret-token", client=client)
    with pytest.raises(ConnectorDeliveryError) as discord_error:
        await discord.send("123", "hello")
    assert "discord-secret-token" not in str(discord_error.value)
    with pytest.raises(ConnectorDeliveryError) as telegram_error:
        await telegram.send("123", "hello")
    assert "telegram-secret-token" not in str(telegram_error.value)
    await client.aclose()

    with pytest.raises(ConnectorDeliveryError):
        await DiscordConnector("token", client=client).send("bad channel/name", "hello")
    await client.aclose()
    with pytest.raises(ConnectorDeliveryError):
        await TelegramConnector("token", client=client).send("123", "x" * 5000)
    await client.aclose()


def test_connector_status_reports_configuration_without_tokens() -> None:
    settings = Settings(
        _env_file=None,
        discord_bot_token="discord-secret-token",
        telegram_bot_token=None,
    )
    status = connector_status(settings)
    assert status["discord"]["configured"] is True
    assert status["discord"]["provider"] == "discord"
    assert status["telegram"]["configured"] is False
    assert status["telegram"]["provider"] is None
    assert "discord-secret-token" not in json.dumps(status)
