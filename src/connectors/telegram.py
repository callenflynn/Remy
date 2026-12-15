from src.connectors.base import Connector


class TelegramConnector(Connector):
    name = "telegram"

    async def send(self, conversation_key: str, text: str) -> None:
        raise NotImplementedError(
            "Telegram delivery is not wired yet. Add the bot token and event adapter behind this boundary."
        )
