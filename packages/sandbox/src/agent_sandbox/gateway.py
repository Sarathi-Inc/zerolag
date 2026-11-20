"""The sandbox gateway: how the worker reaches a sandbox (ADR 0010 §3-4, #113).

Sandboxes sit on internal networks with no published ports, so nothing outside can
reach them, and they can't reach anything. The launcher joins this gateway to each
sandbox's network; the gateway forwards

    POST /sandboxes/<id>/v1/run                ->  http://ab-sbx-<id>:8484/v1/run
    GET  /sandboxes/<id>/healthz               ->  http://ab-sbx-<id>:8484/healthz
    POST /sandboxes/<id>/mcp/<source>/v1/call  ->  http://ab-mcp-<id>-<source>:8484/v1/call

and nothing else. A sandbox it can't connect to is 503 (nothing was sent); one that
goes away after it had the request is 502 (it may have acted). It holds no secrets
and no runtime socket: the caller's bearer
token (the sandbox's own) passes through, and the sandbox checks it.

It listens only on its control address (GATEWAY_BIND, by default the address it has
when it starts, before any sandbox network is joined), so a sandbox can't connect to
it. A name resolves only on networks the launcher joined it to, so it can't be
pointed anywhere else.
"""

from __future__ import annotations

import http.client
import logging
import os
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .launcher import MCP_PREFIX, PORT, PREFIX

log = logging.getLogger("agent_sandbox.gateway")
_ROUTE = re.compile(r"^/sandboxes/(?P<sid>[0-9a-f]{24})(?P<rest>/v1/run|/healthz)$")
_MCP = re.compile(
    r"^/sandboxes/(?P<sid>[0-9a-f]{24})/mcp/(?P<source>[a-z0-9][a-z0-9-]{0,30})/v1/call$"
)
MAX_BODY = 16 * 2**20
FORWARDED = ("authorization", "content-type")


class Handler(BaseHTTPRequestHandler):
    timeout_seconds = 130.0
    server_version = "agent-builder-sandbox-gateway"
    sys_version = ""

    def log_message(self, *args: object) -> None:  # paths only, never bodies or headers
        return

    def do_GET(self) -> None:
        self._forward("GET")

    def do_POST(self) -> None:
        self._forward("POST")

    def _forward(self, method: str) -> None:
        match = _ROUTE.match(self.path)
        mcp = _MCP.match(self.path) if method == "POST" else None
        allowed = match and (method, match["rest"]) in (("GET", "/healthz"), ("POST", "/v1/run"))
        if mcp:
            host, path = f"{MCP_PREFIX}{mcp['sid']}-{mcp['source']}", "/v1/call"
        elif allowed:
            host, path = PREFIX + match["sid"], match["rest"]
        else:
            return self._reply(404, b'{"error":"not found"}')
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._reply(413, b'{"error":"request too large"}')
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() in FORWARDED}
        target = http.client.HTTPConnection(host, PORT, timeout=self.timeout_seconds)
        try:
            try:
                target.connect()
            except OSError:
                # Unknown, gone, or not joined to us (the same answer for all three).
                # Nothing reached the sandbox, so the call is safe to retry.
                return self._reply(
                    503, b'{"error":"sandbox unavailable","retryable":true,"sent":false}'
                )
            try:
                target.request(method, path, body=body, headers=headers)
                response = target.getresponse()
                data = response.read()
            except OSError:
                # The sandbox had the request and went away: it may have acted (#115).
                return self._reply(
                    502, b'{"error":"the sandbox went away mid-call","retryable":true,"sent":null}'
                )
        finally:
            target.close()
        log.info("%s %s -> %s", method, host, response.status)
        self._reply(response.status, data, response.getheader("Content-Type"))

    def _reply(self, status: int, data: bytes, content_type: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type or "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def control_address() -> str:
    return os.environ.get("GATEWAY_BIND") or socket.gethostbyname(socket.gethostname())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    address = control_address()
    port = int(os.environ.get("GATEWAY_PORT", "8486"))
    server = ThreadingHTTPServer((address, port), Handler)
    log.info("listening on %s:%s only", address, port)
    server.serve_forever()


if __name__ == "__main__":
    main()
