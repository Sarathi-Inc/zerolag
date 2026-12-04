"""Browserbase provider over REST v1. Errors are plain sentences: no key, URL or ids in them."""

import logging
from datetime import UTC, datetime
from typing import Any

import httpx

from zerolag.browser.provider import BrowserError, Session
from zerolag.config import Settings

log = logging.getLogger(__name__)

MSG_DOWN = "The browser service didn't answer. Try again."
MSG_KEY = "The browser service key was refused. Check the Browserbase settings."
MSG_BUSY = "The browser service is busy. Try again in a moment."
MSG_REFUSED = "The browser service refused that request."


def browserbase_configured(settings: Settings | None = None) -> bool:
    s = settings or Settings()
    return bool(
        s.browserbase_api_key.get_secret_value().strip() and s.browserbase_project_id.strip()
    )


class BrowserbaseProvider:
    def __init__(
        self, api_key: str, project_id: str, base_url: str, http: httpx.AsyncClient
    ) -> None:
        self._key = api_key
        self._project = project_id
        self._base = base_url.rstrip("/")
        self._http = http

    @classmethod
    def from_settings(cls, settings: Settings, http: httpx.AsyncClient) -> "BrowserbaseProvider":
        return cls(
            settings.browserbase_api_key.get_secret_value(),
            settings.browserbase_project_id,
            settings.browserbase_base_url,
            http,
        )

    async def _call(
        self, method: str, path: str, *, json: dict[str, Any] | None = None, tolerate_404=False
    ) -> Any:
        try:
            r = await self._http.request(
                method,
                f"{self._base}{path}",
                json=json,
                headers={"X-BB-API-Key": self._key},
                timeout=30,
            )
        except httpx.HTTPError:
            raise BrowserError(MSG_DOWN) from None
        if r.status_code == 404 and tolerate_404:
            return {}
        if r.status_code in (401, 403):
            raise BrowserError(MSG_KEY)
        if r.status_code == 429:
            raise BrowserError(MSG_BUSY)
        if r.status_code >= 500:
            raise BrowserError(MSG_DOWN)
        if r.status_code >= 400:
            raise BrowserError(MSG_REFUSED)
        if not r.content:
            return {}
        try:
            return r.json()
        except ValueError:
            raise BrowserError(MSG_DOWN) from None

    async def create_session(
        self, owner_id: str, *, context_id: str | None, keep_alive_s: int
    ) -> Session:
        body: dict[str, Any] = {
            "projectId": self._project,
            "keepAlive": False,
            "timeout": max(60, int(keep_alive_s)),
            "userMetadata": {"owner": owner_id},
        }
        if context_id:
            body["browserSettings"] = {"context": {"id": context_id, "persist": True}}
        data = await self._call("POST", "/sessions", json=body)
        sid, cdp = data.get("id"), data.get("connectUrl")
        if not sid or not cdp:
            raise BrowserError(MSG_DOWN)
        live: str | None = None
        try:
            dbg = await self._call("GET", f"/sessions/{sid}/debug")
            live = dbg.get("debuggerFullscreenUrl") or None
        except BrowserError:
            live = None  # a missing live view must not fail the run
        return Session(id=sid, cdp_url=cdp, live_view_url=live)

    async def close(self, session_id: str) -> None:
        await self._call(
            "POST",
            f"/sessions/{session_id}",
            json={"projectId": self._project, "status": "REQUEST_RELEASE"},
            tolerate_404=True,
        )

    async def create_context(self, owner_id: str) -> str:
        data = await self._call("POST", "/contexts", json={"projectId": self._project})
        if not data.get("id"):
            raise BrowserError(MSG_DOWN)
        return data["id"]

    async def delete_context(self, context_id: str) -> None:
        await self._call("DELETE", f"/contexts/{context_id}", tolerate_404=True)

    async def session_minutes(self, session_id: str) -> float:
        data = await self._call("GET", f"/sessions/{session_id}")
        start, end = data.get("startedAt"), data.get("endedAt")
        if not start:
            return 0.0
        try:
            t0 = datetime.fromisoformat(start)
            t1 = datetime.fromisoformat(end) if end else datetime.now(UTC)
        except ValueError:
            return 0.0
        return max(0.0, (t1 - t0).total_seconds() / 60)
