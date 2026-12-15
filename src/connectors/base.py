from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class IncomingMessage:
    connector: str
    external_user_id: str
    text: str
    conversation_key: str


class Connector(Protocol):
    name: str

    async def send(self, conversation_key: str, text: str) -> None: ...
