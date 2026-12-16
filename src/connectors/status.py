from __future__ import annotations

from src.api.config import Settings


def _state(configured: bool, provider: str) -> dict[str, object]:
    return {
        "configured": configured,
        "provider": provider if configured else None,
        "model": None,
    }


def connector_status(settings: Settings) -> dict[str, dict[str, object]]:
    """Report whether server-side connector credentials are configured without exposing them."""
    return {
        "discord": _state(bool(settings.discord_bot_token), "discord"),
        "telegram": _state(bool(settings.telegram_bot_token), "telegram"),
    }
