"""Custom connections: an API-key HTTP service ("http") or a remote MCP server ("mcp").

Both run through the same app_list / app_run checks as any other app. The URL is checked
on every request and the connection is pinned to the checked public address, so a name
that later points at a private address (or a redirect there) is refused. Secrets are
encrypted at rest and never returned. Errors are plain sentences; they never carry the
key, the URL or headers.
"""

import asyncio
import ipaddress
import json
import logging
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

import httpx
import httpx2
from sqlalchemy import select

from zerolag.config import Settings
from zerolag.connections import crypto
from zerolag.connections.composio import ComposioError
from zerolag.connections.models import Connection
from zerolag.connections.provider import ActionInfo, AppInfo, ConnectStart
from zerolag.tools.public_fetch import (
    CONNECT_TIMEOUT_S,
    NOT_PUBLIC,
    FetchFailed,
    NotPublic,
    _check_url,
    _resolve,
    system_resolver,
)

log = logging.getLogger(__name__)

TIMEOUT_S = 20.0
BODY_CAP = 1_000_000
MSG_TIMEOUT = "That app didn't answer in time."
MSG_RECONNECT = "That app needs reconnecting."
MSG_UNREACHABLE = "Zerolag couldn't reach that app."
MSG_BAD_PATH = "That path isn't allowed. Use a path inside the app's own address."
MSG_USERINFO = "Put the key in the key field, not in the address."
MSG_BAD_HEADER = "That header name isn't allowed. Use letters, digits and dashes only."
MSG_BAD_PREFIX = "That key prefix isn't allowed. Use plain printable characters."
HIDDEN = "[hidden]"
MAX_TOOLS = 200
SCHEMA_CAP = 20_000
_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_BAD_HEADERS = {"host", "content-length", "transfer-encoding", "connection"}
MSG_BAD_METHOD = "That method isn't supported."
MSG_BAD_CONFIG = "That app's saved settings aren't valid; reconnect the app."
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_STATUS_REFUSED = "That app refused the request."


class CustomError(ComposioError):
    """A plain sentence that is safe to show; app_run passes it through as is."""


def custom_app_slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "app"


def check_address(url: str) -> None:
    """Raises CustomError unless `url` could be public: no key in it, a web scheme, a usual
    port, and no private literal or local name (the name itself is resolved on each call)."""
    try:
        if httpx.URL(url).userinfo:
            raise CustomError(MSG_USERINFO)
        _check_url(url)
    except httpx.InvalidURL:
        raise CustomError("That isn't a valid web address.") from None
    except NotPublic:
        raise CustomError(NOT_PUBLIC) from None
    except FetchFailed as exc:
        raise CustomError(str(exc)) from None


def build_connection(
    owner_id: str,
    kind: str,
    label: str,
    config: dict[str, Any],
    secret: str | None,
    settings: Settings | None = None,
) -> Connection:
    """A new, active custom Connection with its secret encrypted. Raises CustomError for a
    URL that can never be public (private literal, bad scheme, odd port, local name)."""
    if kind not in ("http", "mcp"):
        raise CustomError(MSG_BAD_CONFIG)
    url = config.get("base_url" if kind == "http" else "url")
    if not isinstance(url, str):
        raise CustomError(MSG_BAD_CONFIG)
    check_address(url)
    if kind == "http":
        header = config.get("auth_header", "Authorization")
        prefix = config.get("auth_prefix", "Bearer ")
        if (
            not isinstance(header, str)
            or not _HEADER_NAME.match(header)
            or header.lower() in _BAD_HEADERS
        ):
            raise CustomError(MSG_BAD_HEADER)
        if (
            not isinstance(prefix, str)
            or len(prefix) > 64
            or not all(" " <= c <= "~" for c in prefix)
        ):
            raise CustomError(MSG_BAD_PREFIX)
    keep = {"base_url", "auth_header", "auth_prefix"} if kind == "http" else {"url"}
    clean = {k: v for k, v in config.items() if k in keep and isinstance(v, str)}
    try:
        cipher = crypto.encrypt(secret, settings) if secret else None
    except crypto.ConnectionsError as exc:
        raise CustomError(str(exc)) from None
    return Connection(
        owner_id=owner_id,
        provider=kind,
        app=f"custom-{custom_app_slug(label)}",
        label=label,
        status="active",
        config=clean,
        secret_ciphertext=cipher,
    )


async def _public_ips(url: str, resolver) -> tuple[httpx.URL, str, list[str]]:
    """Check the URL and resolve it; raise CustomError unless every answer is public."""
    try:
        parsed, host, literal = _check_url(url)
        ips = [literal] if literal else await _resolve(resolver, host)
    except NotPublic:
        raise CustomError(NOT_PUBLIC) from None
    except FetchFailed as exc:
        raise CustomError(str(exc)) from None
    return parsed, host, ips


def _ip_netloc(ip: str) -> str:
    return f"[{ip}]" if ipaddress.ip_address(ip).version == 6 else ip


class _PinnedTransport(httpx2.AsyncBaseTransport):
    """The MCP client's transport: checks every request (so every same-origin redirect
    too), then connects to the checked address with the name kept for Host and TLS."""

    def __init__(self, resolver) -> None:
        self._resolver = resolver
        self._inner = httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        parsed, host, ips = await _public_ips(str(request.url), self._resolver)
        headers = httpx2.Headers(request.headers)
        headers["Host"] = f"[{host}]" if ":" in host else host
        if parsed.port is not None:
            headers["Host"] += f":{parsed.port}"
        ext = dict(request.extensions)
        if request.url.scheme == "https":
            ext["sni_hostname"] = host
        pinned = httpx2.Request(
            request.method,
            request.url.copy_with(host=ips[0]),
            headers=headers,
            stream=request.stream,
            extensions=ext,
        )
        return await self._inner.handle_async_request(pinned)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _redact(value: Any, secret: str | None) -> Any:
    """The value with every occurrence of the secret hidden, in any nested string."""
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, HIDDEN)
    if isinstance(value, list):
        return [_redact(v, secret) for v in value]
    if isinstance(value, dict):
        return {_redact(k, secret): _redact(v, secret) for k, v in value.items()}
    return value


def _clean_path(path: Any) -> str:
    if not isinstance(path, str) or not path or len(path) > 2000:
        raise CustomError(MSG_BAD_PATH)
    decoded = path
    for _ in range(5):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    else:
        raise CustomError(MSG_BAD_PATH)
    if (
        "://" in decoded
        or decoded.startswith("//")
        or "\\" in decoded
        or "?" in path
        or "#" in path
        or any(ord(c) < 32 for c in decoded)
        or ".." in decoded.split("/")
        or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", decoded)
    ):
        raise CustomError(MSG_BAD_PATH)
    return "/" + path.lstrip("/")


def _target_url(base_url: str, path: str, query: Any) -> httpx.URL:
    base = httpx.URL(base_url.rstrip("/"))
    url = base.copy_with(path=base.path.rstrip("/") + _clean_path(path))
    if query is not None:
        if not isinstance(query, dict):
            raise CustomError(MSG_BAD_PATH)
        url = url.copy_with(params={str(k): str(v) for k, v in query.items()})
    if url.host != base.host or url.scheme != base.scheme or url.port != base.port:
        raise CustomError(MSG_BAD_PATH)
    return url


_REQUEST_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "A path under the app's address, e.g. /v1/items"},
        "query": {"type": "object", "description": "Query string values"},
        "body": {"description": "A JSON body for POST, PUT or PATCH"},
    },
    "required": ["path"],
}


class CustomProvider:
    """One instance per kind ("http" or "mcp"). It finds the owner's connection itself,
    because list_actions is asked by app slug only."""

    def __init__(
        self,
        kind: str,
        sessionmaker,
        *,
        resolver=system_resolver,
        transport_factory: Callable[[], Any] | None = None,
        timeout_s: float = TIMEOUT_S,
        settings: Settings | None = None,
    ) -> None:
        self.kind = kind
        self._settings = settings
        self._sessionmaker = sessionmaker
        self._resolver = resolver
        self._transport_factory = transport_factory
        self._timeout = timeout_s

    # ---- protocol -----------------------------------------------------------------

    async def list_apps(self, owner_id: str, query: str, limit: int) -> list[AppInfo]:
        return []  # custom apps are the owner's own connections, not a catalogue

    async def connect(self, owner_id: str, app: str, redirect_url: str) -> ConnectStart:
        raise CustomError("Add custom apps with their address and key.")

    async def refresh_status(self, owner_id: str, connection: Connection) -> str:
        return connection.status

    async def disconnect(self, owner_id: str, connection: Connection) -> None:
        return None

    async def list_actions(self, owner_id: str, app: str) -> list[ActionInfo]:
        conn = await self._find(owner_id, app)
        if self.kind == "http":
            return [
                ActionInfo(
                    "get",
                    "GET a path under this app's address and return the JSON or text.",
                    _REQUEST_SCHEMA,
                    "read",
                ),
                ActionInfo(
                    "request",
                    "Call this app with method (POST, PUT, PATCH or DELETE), path, "
                    "optional query and body. Changes data, so it needs approval.",
                    {
                        **_REQUEST_SCHEMA,
                        "properties": {
                            **_REQUEST_SCHEMA["properties"],
                            "method": {"type": "string", "enum": list(HTTP_METHODS)},
                        },
                        "required": ["method", "path"],
                    },
                    "write",
                ),
            ]
        return await self._guarded(self._mcp_list(conn))

    async def execute(
        self, owner_id: str, connection: Connection, action: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if self.kind == "http":
            return await self._guarded(self._http_run(connection, action, args))
        return await self._guarded(self._mcp_call(connection, action, args))

    # ---- shared -------------------------------------------------------------------

    async def _find(self, owner_id: str, app: str) -> Connection:
        async with self._sessionmaker() as db:
            rows = list(
                (
                    await db.scalars(
                        select(Connection)
                        .where(
                            Connection.owner_id == owner_id,
                            Connection.app == app,
                            Connection.provider == self.kind,
                        )
                        .order_by(Connection.created_at.desc())
                    )
                ).all()
            )
        for row in rows:
            if row.status == "active":
                return row
        if rows:
            return rows[0]
        raise CustomError("That app isn't connected.")

    async def _guarded(self, coro):
        try:
            async with asyncio.timeout(self._timeout):
                return await coro
        except CustomError:
            raise
        except TimeoutError:
            raise CustomError(MSG_TIMEOUT) from None
        except (httpx.TimeoutException, httpx2.TimeoutException):
            raise CustomError(MSG_TIMEOUT) from None
        except Exception as exc:  # noqa: BLE001 - never leak URLs or headers
            for inner in getattr(exc, "exceptions", ()):
                if isinstance(inner, CustomError):
                    raise inner from None
            log.info("custom connection call failed: %s", type(exc).__name__)
            raise CustomError(MSG_UNREACHABLE) from None

    def _secret(self, conn: Connection) -> str | None:
        if not conn.secret_ciphertext:
            return None
        try:
            return crypto.decrypt(conn.secret_ciphertext, self._settings)
        except crypto.ConnectionsError:
            raise CustomError(MSG_RECONNECT) from None

    # ---- http ---------------------------------------------------------------------

    async def _http_run(
        self, conn: Connection, action: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        cfg = conn.config or {}
        base_url = cfg.get("base_url")
        if not isinstance(base_url, str):
            raise CustomError(MSG_BAD_CONFIG)
        if action == "get":
            method = "GET"
        elif action == "request":
            method = str(args.get("method", "")).upper()
            if method not in HTTP_METHODS:
                raise CustomError(MSG_BAD_METHOD)
        else:
            raise CustomError("That app has no such action.")
        url = _target_url(base_url, args.get("path"), args.get("query"))
        headers = {"Accept": "application/json, text/plain;q=0.9, */*;q=0.1"}
        key = self._secret(conn)
        if key:
            headers[cfg.get("auth_header") or "Authorization"] = (
                cfg.get("auth_prefix", "Bearer ") + key
            )
        body = args.get("body") if method in ("POST", "PUT", "PATCH") else None
        _, host, ips = await _public_ips(str(url), self._resolver)
        if self._transport_factory is not None:
            client = httpx.AsyncClient(
                transport=self._transport_factory(), trust_env=False, follow_redirects=False
            )
            targets = [(url, headers, {})]
        else:
            client = httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(None, connect=CONNECT_TIMEOUT_S),
            )
            host_header = f"[{host}]" if ":" in host else host
            if url.port is not None:
                host_header += f":{url.port}"
            ext = {"sni_hostname": host} if url.scheme == "https" else {}
            targets = [
                (url.copy_with(host=ip), {**headers, "Host": host_header}, ext) for ip in ips
            ]
        async with client:
            for i, (target, hdrs, ext) in enumerate(targets):
                try:
                    out = await self._http_once(client, method, target, hdrs, ext, body)
                    return _redact(out, key)
                except httpx.ConnectError:
                    if i == len(targets) - 1:
                        raise
        raise CustomError(MSG_UNREACHABLE)

    async def _http_once(self, client, method, url, headers, ext, body) -> dict[str, Any]:
        request = client.build_request(method, url, headers=headers, json=body, extensions=ext)
        response = await client.send(request, stream=True, follow_redirects=False)
        try:
            chunks: list[bytes] = []
            size = 0
            truncated = False
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > BODY_CAP:
                    chunks.append(chunk[: len(chunk) - (size - BODY_CAP)])
                    truncated = True
                    break
                chunks.append(chunk)
            raw = b"".join(chunks)
            status = response.status_code
            ctype = response.headers.get("content-type", "").lower()
        finally:
            await response.aclose()
        if status == 401:
            raise CustomError(MSG_RECONNECT)
        text = raw.decode("utf-8", "replace")
        parsed: Any = text
        if "json" in ctype and not truncated:
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = text
        out: dict[str, Any] = {"status": status, "body": parsed}
        if truncated:
            out["truncated"] = True
        return out

    # ---- mcp ----------------------------------------------------------------------

    def _mcp_client(self, conn: Connection) -> httpx2.AsyncClient:
        headers = {}
        if key := self._secret(conn):
            headers["Authorization"] = f"Bearer {key}"
        transport = (
            self._transport_factory()
            if self._transport_factory is not None
            else _PinnedTransport(self._resolver)
        )
        return httpx2.AsyncClient(
            transport=transport,
            headers=headers,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx2.Timeout(self._timeout),
        )

    async def _mcp_session(self, conn: Connection, work):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        url = (conn.config or {}).get("url")
        if not isinstance(url, str):
            raise CustomError(MSG_BAD_CONFIG)
        await _public_ips(url, self._resolver)
        async with (
            self._mcp_client(conn) as http,
            streamable_http_client(url, http_client=http) as streams,
            ClientSession(streams[0], streams[1]) as session,
        ):
            await session.initialize()
            return await work(session)

    async def _mcp_list(self, conn: Connection) -> list[ActionInfo]:
        from mcp_types import PaginatedRequestParams

        async def work(session) -> list[ActionInfo]:
            out: list[ActionInfo] = []
            cursor = None
            for _ in range(20):
                if len(out) >= MAX_TOOLS:
                    break
                page = await session.list_tools(
                    params=PaginatedRequestParams(cursor=cursor) if cursor else None
                )
                for tool in page.tools:
                    if len(out) >= MAX_TOOLS:
                        break
                    ann = tool.annotations
                    hint = None
                    if ann is not None:
                        if ann.read_only_hint is True:
                            hint = "read"
                        elif ann.destructive_hint is True:
                            hint = "delete"
                    schema = tool.input_schema or {}
                    desc = (tool.description or "")[:400]
                    if len(json.dumps(schema, default=str)) > SCHEMA_CAP:
                        schema = {"type": "object"}
                        desc = (desc + " (Its input schema was too large to show.)").strip()
                    out.append(ActionInfo(tool.name, desc, schema, hint or "write"))
                cursor = page.next_cursor
                if not cursor:
                    break
            return out

        return await self._mcp_session(conn, work)

    async def _mcp_call(
        self, conn: Connection, action: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        key = self._secret(conn)

        async def work(session) -> dict[str, Any]:
            res = await session.call_tool(action, args or {})
            text = "\n".join(
                getattr(block, "text", "") for block in res.content if hasattr(block, "text")
            )
            truncated = len(text) > BODY_CAP
            out: dict[str, Any] = {"content": text[:BODY_CAP]}
            if res.structured_content is not None:
                dumped = json.dumps(res.structured_content, default=str)
                if len(dumped) > BODY_CAP:
                    out["structured"] = dumped[:BODY_CAP]
                    truncated = True
                else:
                    out["structured"] = res.structured_content
            if res.is_error:
                out["is_error"] = True
            if truncated:
                out["truncated"] = True
            return _redact(out, key)

        return await self._mcp_session(conn, work)
