"""The provider protocol every connection backend implements."""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from zerolag.connections.models import Connection


@dataclass(frozen=True)
class AppInfo:
    slug: str
    name: str
    logo_url: str | None = None
    categories: list[str] = field(default_factory=list)
    auth: Literal["oauth", "api_key", "none"] = "oauth"


@dataclass(frozen=True)
class ActionInfo:
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    risk_hint: str | None = None


@dataclass(frozen=True)
class ConnectStart:
    connection_id: str
    redirect_url: str | None = None


class ConnectionProvider(Protocol):
    async def list_apps(self, owner_id: str, query: str, limit: int) -> list[AppInfo]: ...

    async def list_actions(self, owner_id: str, app: str) -> list[ActionInfo]: ...

    async def connect(self, owner_id: str, app: str, redirect_url: str) -> ConnectStart: ...

    async def refresh_status(self, owner_id: str, connection: Connection) -> str: ...

    async def execute(
        self, owner_id: str, connection: Connection, action: str, args: dict[str, Any]
    ) -> dict[str, Any]: ...

    async def disconnect(self, owner_id: str, connection: Connection) -> None: ...
