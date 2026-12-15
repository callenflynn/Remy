from src.connectors.base import Connector


class DiscordConnector(Connector):
    name = "discord"

    async def send(self, conversation_key: str, text: str) -> None:
        raise NotImplementedError(
            "Discord delivery is not wired yet. Add the bot token and event adapter behind this boundary."
        )
