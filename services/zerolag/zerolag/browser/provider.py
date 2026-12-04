"""The browser provider protocol and the plain-sentence error."""

from dataclasses import dataclass
from typing import Protocol


class BrowserError(Exception):
    """Carries a plain sentence that is safe to show to people."""


@dataclass(frozen=True)
class Session:
    id: str
    cdp_url: str
    live_view_url: str | None = None


class BrowserProvider(Protocol):
    async def create_session(
        self, owner_id: str, *, context_id: str | None, keep_alive_s: int
    ) -> Session: ...

    async def close(self, session_id: str) -> None: ...

    async def create_context(self, owner_id: str) -> str: ...

    async def delete_context(self, context_id: str) -> None: ...

    async def session_minutes(self, session_id: str) -> float: ...
