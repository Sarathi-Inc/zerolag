"""In-memory, scriptable provider for tests."""

from typing import Any

from zerolag.connections.models import Connection
from zerolag.connections.provider import ActionInfo, AppInfo, ConnectStart
from zerolag.ids import new_id


class FakeProvider:
    def __init__(self) -> None:
        self.apps: list[AppInfo] = []
        self.actions: dict[str, list[ActionInfo]] = {}
        self.results: dict[tuple[str, str], dict[str, Any] | Exception] = {}
        self.statuses: dict[str, str] = {}
        self.calls: list[tuple[str, str, str, dict[str, Any]]] = []
        self.disconnected: list[str] = []
        self.uploads: list[tuple[str, str, str, str, bytes]] = []

    async def list_apps(self, owner_id: str, query: str, limit: int) -> list[AppInfo]:
        q = query.lower()
        hits = [a for a in self.apps if q in a.slug.lower() or q in a.name.lower()]
        return hits[:limit]

    async def list_actions(self, owner_id: str, app: str) -> list[ActionInfo]:
        return list(self.actions.get(app, []))

    async def connect(self, owner_id: str, app: str, redirect_url: str) -> ConnectStart:
        ref = new_id("fake")
        return ConnectStart(connection_id=ref, redirect_url=f"https://fake.test/auth/{app}/{ref}")

    async def refresh_status(self, owner_id: str, connection: Connection) -> str:
        return self.statuses.get(connection.id, connection.status)

    async def execute(
        self, owner_id: str, connection: Connection, action: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((owner_id, connection.app, action, args))
        result = self.results.get((connection.app, action), {"ok": True})
        if isinstance(result, Exception):
            raise result
        return result

    async def upload_file(
        self, owner_id: str, app: str, action: str, filename: str, mimetype: str, content: bytes
    ) -> str:
        self.uploads.append((app, action, filename, mimetype, content))
        return f"fake/{app}/{len(self.uploads)}/{filename}"

    async def disconnect(self, owner_id: str, connection: Connection) -> None:
        self.disconnected.append(connection.id)
