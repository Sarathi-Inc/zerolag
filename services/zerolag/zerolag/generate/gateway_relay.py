"""A local HTTP listener that lets an agent running as a subprocess reach this Zerolag
app's model gateway (`/gateway/*`) and tool gateway (`/tools/*`).

A `task` build starts its agent as a real process (so a test can kill and restart it),
which can't share the in-process ASGI client a quick build uses. The relay listens on
`127.0.0.1` on a free port and forwards those two paths to the Zerolag app in-process,
through ASGITransport, streaming each response back. Every other path is a 404.

It also notes what it forwarded, for the build's checks: each tool call (the run ID the
agent sent, the tool and its input) and how many calls Zerolag refused with a 429.
"""

import asyncio
import contextlib
import logging
import posixpath
import socket
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx2
import uvicorn
from fastapi import FastAPI

log = logging.getLogger(__name__)

PREFIXES = ("/gateway/", "/tools/")
INTERNAL_BASE_URL = "http://zerolag.internal"
# Hop-by-hop headers (and the ones the next hop sets itself) are never passed on.
_DROP_REQUEST = frozenset({"host", "content-length", "connection", "transfer-encoding"})
_DROP_RESPONSE = frozenset({"connection", "transfer-encoding", "keep-alive"})
STOP_TIMEOUT_S = 5


@dataclass
class ToolCall:
    run_id: str | None
    name: str
    body: bytes
    status: int | None = None  # Zerolag's answer; None while in flight (or never answered)


class _Server(uvicorn.Server):
    """uvicorn without its signal handlers: the relay runs inside Zerolag's own process,
    whose handlers must stay as they are (two relays at once would restore them out of
    order)."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class GatewayRelay:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.tool_calls: list[ToolCall] = []
        self.refused = 0  # responses with status 429 (the daily cap, a rate limit)
        self._client: httpx2.AsyncClient | None = None
        self._server: _Server | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> str:
        """Start listening; returns the base URL (`http://127.0.0.1:<port>`)."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        self._client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url=INTERNAL_BASE_URL, timeout=None
        )
        config = uvicorn.Config(
            self._asgi,
            interface="asgi3",
            lifespan="off",
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=STOP_TIMEOUT_S,
        )
        self._server = _Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[sock]))
        while not self._server.started:
            if self._task.done():  # it failed to start: raise its error
                sock.close()
                await self._task
                raise RuntimeError("The gateway relay didn't start.")
            await asyncio.sleep(0.01)
        return f"http://127.0.0.1:{port}"

    async def stop(self) -> None:
        """Stop listening and close the in-process client. Safe to call twice."""
        try:
            if self._server is not None and self._task is not None:
                self._server.should_exit = True
                try:
                    await asyncio.wait_for(asyncio.shield(self._task), STOP_TIMEOUT_S + 5)
                except TimeoutError:
                    self._server.force_exit = True
                    self._task.cancel()
                    with contextlib.suppress(BaseException):
                        await self._task
        finally:
            self._server = self._task = None
            if self._client is not None:
                await self._client.aclose()
                self._client = None

    async def _asgi(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        path: str = scope["path"]
        if not _allowed(path) or self._client is None:
            await _plain(send, 404, b"Not found")
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        headers = [
            (k.decode("latin-1"), v.decode("latin-1"))
            for k, v in scope["headers"]
            if k.decode("latin-1").lower() not in _DROP_REQUEST
        ]
        call: ToolCall | None = None
        if path.startswith("/tools/"):
            run_id = next((v for k, v in headers if k.lower() == "x-zerolag-run-id"), None)
            call = ToolCall(run_id, path.removeprefix("/tools/"), bytes(body))
            self.tool_calls.append(call)
        query = scope.get("query_string", b"").decode("latin-1")
        url = path + (f"?{query}" if query else "")
        try:
            request = self._client.build_request(
                scope["method"], url, headers=headers, content=bytes(body)
            )
            response = await self._client.send(request, stream=True)
        except Exception:
            log.warning("the gateway relay couldn't forward a call", exc_info=True)
            await _plain(send, 502, b"Zerolag couldn't take the call.")
            return
        if call is not None:
            call.status = response.status_code
        try:
            if response.status_code == 429:
                self.refused += 1
            await send(
                {
                    "type": "http.response.start",
                    "status": response.status_code,
                    "headers": [
                        (k.encode("latin-1"), v.encode("latin-1"))
                        for k, v in response.headers.multi_items()
                        if k.lower() not in _DROP_RESPONSE
                    ],
                }
            )
            async for chunk in response.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            await response.aclose()


def _allowed(path: str) -> bool:
    """Only the two gateways, and only paths that stay inside them: `scope["path"]` is
    percent-decoded but keeps dot segments, which the forwarding client would resolve
    (`/gateway/../api/...` must never reach the rest of the app)."""
    if any(c in "\\?#%" or ord(c) < 0x20 or ord(c) == 0x7F for c in path):
        return False  # backslashes, a query or fragment, still-encoded text, control chars
    if any(seg in (".", "..") for seg in path.split("/")):
        return False
    return path.startswith(PREFIXES) and posixpath.normpath(path).startswith(PREFIXES)


async def _plain(send: Any, status: int, text: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(text)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": text})
