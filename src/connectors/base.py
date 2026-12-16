from dataclasses import dataclass
from typing import Protocol


class ConnectorError(RuntimeError):
    """Base error for server-side connector delivery failures."""


class ConnectorNotConfigured(ConnectorError):
    """Raised when the connector's server-side credential is missing."""


class ConnectorDeliveryError(ConnectorError):
    """Raised when an external provider rejects or fails a delivery."""


@dataclass(frozen=True)
class IncomingMessage:
    connector: str
    external_user_id: str
    text: str
    conversation_key: str


class Connector(Protocol):
    name: str

    async def send(self, conversation_key: str, text: str) -> None: ...
