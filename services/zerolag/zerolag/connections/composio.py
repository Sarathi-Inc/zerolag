"""Composio provider over the REST API v3 (managed auth).

Errors are plain sentences. The key, URL and headers never appear in them.
"""

import hashlib
import logging
import time
from typing import Any
from urllib.parse import quote

import httpx

from zerolag.config import Settings
from zerolag.connections.models import Connection
from zerolag.connections.provider import ActionInfo, AppInfo, ConnectStart

log = logging.getLogger(__name__)

CATALOGUE_TTL_SECONDS = 3600
DESCRIPTION_CAP = 400
MSG_DOWN = "Composio didn't answer. Try again."
MSG_RECONNECT = "That app needs reconnecting."
MSG_REFUSED = "Composio refused that action."

_STATUS_MAP = {
    "ACTIVE": "active",
    "EXPIRED": "expired",
    "INACTIVE": "expired",
    "INITIATED": "pending",
    "INITIALIZING": "pending",
    "FAILED": "error",
}


class ComposioError(Exception):
    """Carries a plain sentence that is safe to show to people."""


def composio_configured(settings: Settings | None = None) -> bool:
    return bool((settings or Settings()).composio_api_key.get_secret_value().strip())


def map_status(raw: str | None, reason: str | None = None) -> str:
    if (raw or "").upper() == "EXPIRED" and "did not complete" in (reason or "").lower():
        return "error"  # an abandoned attempt, not a grant that died
    return _STATUS_MAP.get((raw or "").upper(), "error")


def _items(body: Any) -> list[dict[str, Any]]:
    if isinstance(body, list):
        return body
    return list((body or {}).get("items") or [])


# Actions the default toolkit version doesn't have, each pinned to the version that does.
ACTION_VERSIONS = {
    "SUPABASE_GET_STORAGE_BUCKET": "20261211_00",
    "SUPABASE_GET_STORAGE_OBJECT_INFO": "20261211_00",
    "SUPABASE_UPLOAD_STORAGE_OBJECT": "20261211_00",
}
CALL_TIMEOUT_S = 30.0
UPLOAD_TIMEOUT_S = 120.0
ACTION_TIMEOUTS = {"SUPABASE_UPLOAD_STORAGE_OBJECT": UPLOAD_TIMEOUT_S}


class ComposioProvider:
    """Share one instance per process: the catalogue and auth-config caches live on it."""

    def __init__(self, api_key: str, base_url: str, http: httpx.AsyncClient) -> None:
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._http = http
        self._apps: tuple[float, list[AppInfo]] | None = None
        self._auth_configs: dict[str, str] = {}

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        account_call: bool = False,
        timeout_s: float = CALL_TIMEOUT_S,
    ) -> Any:
        try:
            r = await self._http.request(
                method,
                f"{self._base}{path}",
                params=params,
                json=json,
                headers={"x-api-key": self._key},
                timeout=timeout_s,
            )
        except httpx.HTTPError:
            raise ComposioError(MSG_DOWN) from None
        if r.status_code >= 500 or r.status_code == 429:
            raise ComposioError(MSG_DOWN)
        if r.status_code in (401, 410) or (account_call and r.status_code == 404):
            raise ComposioError(MSG_RECONNECT)
        if r.status_code >= 400:
            raise ComposioError(MSG_REFUSED)
        if not r.content:
            return {}
        try:
            return r.json()
        except ValueError:
            raise ComposioError(MSG_DOWN) from None

    @staticmethod
    def user_id(owner_id: str) -> str:
        return f"zl_{owner_id}"

    async def _catalogue(self) -> list[AppInfo]:
        now = time.monotonic()
        if self._apps and now - self._apps[0] < CATALOGUE_TTL_SECONDS:
            return self._apps[1]
        apps: list[AppInfo] = []
        cursor: str | None = None
        for _ in range(30):
            params: dict[str, Any] = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            body = await self._call("GET", "/toolkits", params=params)
            for t in _items(body):
                if t.get("no_auth") or not t.get("slug"):
                    continue
                meta = t.get("meta") or {}
                schemes = [s.upper() for s in (t.get("auth_schemes") or [])]
                managed = t.get("composio_managed_auth_schemes") or []
                if managed:
                    auth = "oauth"
                elif "API_KEY" in schemes:
                    auth = "api_key"
                else:
                    continue  # custom-OAuth only: we hold no client credentials
                apps.append(
                    AppInfo(
                        slug=t["slug"].lower(),
                        name=t.get("name") or t["slug"],
                        logo_url=meta.get("logo"),
                        categories=[
                            c["name"] for c in (meta.get("categories") or []) if c.get("name")
                        ],
                        auth=auth,
                    )
                )
            cursor = (body or {}).get("next_cursor") if isinstance(body, dict) else None
            if not cursor:
                break
        self._apps = (now, apps)
        return apps

    async def list_apps(self, owner_id: str, query: str, limit: int) -> list[AppInfo]:
        q = query.strip().lower()
        apps = await self._catalogue()
        hits = [a for a in apps if not q or q in a.slug or q in a.name.lower()]
        return hits[:limit]

    async def list_actions(self, owner_id: str, app: str) -> list[ActionInfo]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(30):
            params: dict[str, Any] = {"toolkit_slug": app.lower(), "limit": 100}
            if cursor:
                params["cursor"] = cursor
            body = await self._call("GET", "/tools", params=params)
            items.extend(_items(body))
            cursor = body.get("next_cursor") if isinstance(body, dict) else None
            if not cursor:
                break
        out: list[ActionInfo] = []
        for t in items:
            name = t.get("slug") or t.get("name")
            if not name:
                continue
            tags = t.get("tags") or []
            hint = ",".join(str(x) for x in tags) if tags else None
            out.append(
                ActionInfo(
                    name=name,
                    description=(t.get("description") or "")[:DESCRIPTION_CAP],
                    input_schema=t.get("input_parameters") or {},
                    risk_hint=hint,
                )
            )
        return out

    async def _auth_config_id(self, app: str) -> str:
        slug = app.lower()
        if slug in self._auth_configs:
            return self._auth_configs[slug]
        body = await self._call("GET", "/auth_configs", params={"toolkit_slug": slug, "limit": 50})
        for cfg in _items(body):
            cfg_slug = ((cfg.get("toolkit") or {}).get("slug") or "").lower()
            managed = cfg.get("is_composio_managed") or cfg.get("type") == "default"
            if cfg_slug == slug and cfg.get("id") and managed and cfg.get("status") != "DISABLED":
                self._auth_configs[slug] = cfg["id"]
                return cfg["id"]
        created = await self._call(
            "POST",
            "/auth_configs",
            json={"toolkit": {"slug": slug}, "auth_config": {"type": "use_composio_managed_auth"}},
        )
        cid = (created.get("auth_config") or {}).get("id") or created.get("id")
        if not cid:
            raise ComposioError(MSG_REFUSED)
        self._auth_configs[slug] = cid
        return cid

    async def connect(self, owner_id: str, app: str, redirect_url: str) -> ConnectStart:
        cid = await self._auth_config_id(app)
        body = await self._call(
            "POST",
            "/connected_accounts/link",
            json={
                "auth_config_id": cid,
                "user_id": self.user_id(owner_id),
                "callback_url": redirect_url,
            },
        )
        account_id = body.get("connected_account_id") or body.get("id")
        if not account_id:
            raise ComposioError(MSG_REFUSED)
        return ConnectStart(connection_id=account_id, redirect_url=body.get("redirect_url"))

    async def refresh_status(self, owner_id: str, connection: Connection) -> str:
        if not connection.provider_ref:
            return "error"
        body = await self._call(
            "GET", f"/connected_accounts/{connection.provider_ref}", account_call=True
        )
        return map_status(body.get("status"), body.get("status_reason"))

    async def execute(
        self, owner_id: str, connection: Connection, action: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "user_id": self.user_id(owner_id),
            "connected_account_id": connection.provider_ref,
            "arguments": args,
        }
        if action in ACTION_VERSIONS:
            payload["version"] = ACTION_VERSIONS[action]
        body = await self._call(
            "POST",
            f"/tools/execute/{quote(action, safe='')}",
            json=payload,
            account_call=True,
            timeout_s=ACTION_TIMEOUTS.get(action, CALL_TIMEOUT_S),
        )
        if body.get("successful") is False:
            # TODO(temporary): show the provider's error text while we find the real SQL issue.
            detail = str(body.get("error") or "")[:500]
            log.info("composio action %s reported failure: %s", action, detail)
            raise ComposioError(f"{MSG_REFUSED} {detail}".strip())
        data = body.get("data")
        return data if isinstance(data, dict) else {"result": data}

    async def upload_file(
        self, owner_id: str, app: str, action: str, filename: str, mimetype: str, content: bytes
    ) -> str:
        """Put a file in Composio's storage for one action's file argument; its storage key
        (an action then takes `{name, mimetype, s3key}`). See
        tests/fixtures/composio_actions.json: `POST /files/upload/request`, then a PUT of the
        bytes to the presigned URL."""
        body = await self._call(
            "POST",
            "/files/upload/request",
            json={
                "toolkit_slug": app.lower(),
                "tool_slug": action,
                "filename": filename,
                "mimetype": mimetype,
                "md5": hashlib.md5(content, usedforsecurity=False).hexdigest(),
            },
        )
        key = body.get("key") if isinstance(body, dict) else None
        url = (body.get("new_presigned_url") or body.get("newPresignedUrl")) if key else None
        if not isinstance(key, str) or not isinstance(url, str):
            raise ComposioError(MSG_REFUSED)
        try:
            r = await self._http.put(
                url, content=content, headers={"Content-Type": mimetype}, timeout=UPLOAD_TIMEOUT_S
            )
        except httpx.HTTPError:
            raise ComposioError(MSG_DOWN) from None
        if r.status_code >= 300:
            raise ComposioError(MSG_DOWN)
        return key

    async def disconnect(self, owner_id: str, connection: Connection) -> None:
        if not connection.provider_ref:
            return
        await self._call(
            "DELETE", f"/connected_accounts/{connection.provider_ref}", account_call=True
        )
