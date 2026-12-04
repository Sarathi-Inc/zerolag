"""Scriptable in-memory provider for tests. No browser: cdp_url is a placeholder."""

from zerolag.browser.provider import BrowserError, Session
from zerolag.ids import new_id


class FakeBrowserProvider:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.closed: list[str] = []
        self.contexts: set[str] = set()
        self.deleted_contexts: list[str] = []
        self.created_with: list[str | None] = []
        self.minutes: dict[str, float] = {}
        self.fail: BrowserError | None = None
        self.live_view = True

    async def create_session(
        self, owner_id: str, *, context_id: str | None, keep_alive_s: int
    ) -> Session:
        if self.fail:
            raise self.fail
        sid = new_id("fakebb")
        s = Session(
            id=sid,
            cdp_url=f"ws://fake.test/{sid}",
            live_view_url=f"https://fake.test/live/{sid}" if self.live_view else None,
        )
        self.sessions[sid] = s
        self.created_with.append(context_id)
        return s

    async def close(self, session_id: str) -> None:
        self.closed.append(session_id)

    async def create_context(self, owner_id: str) -> str:
        if self.fail:
            raise self.fail
        cid = new_id("fakectx")
        self.contexts.add(cid)
        return cid

    async def delete_context(self, context_id: str) -> None:
        self.contexts.discard(context_id)
        self.deleted_contexts.append(context_id)

    async def session_minutes(self, session_id: str) -> float:
        return self.minutes.get(session_id, 0.0)
