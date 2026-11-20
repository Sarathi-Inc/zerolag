"""The MCP host: a stdio MCP server inside a run's sandbox (ADR 0010 §7, #115).

A custom connector's stdio MCP server ships as its own image, built on
`deploy/mcp-base`. This bridge is the image's entrypoint. The launcher starts it in
the run's sandbox, on the sandbox's network and with the same baseline; the worker
reaches it through the gateway:

    POST /v1/call   {binding, declared, idempotency_prop, arguments, credential}
                    -> {ok, output} or {ok: false, error: {code, message, retryable, sent}}
    GET  /healthz

Each call starts the server afresh over stdio (`MCP_SERVER_COMMAND`, a JSON list),
with only the SDK's safe environment, the image's own settings (`MCP_SERVER_ENV`, a
JSON object), the sandbox's egress proxy, and the call's credential in
`AGENT_BUILDER_CREDENTIAL`. Nothing survives the call: not a process, not a variable.
The session checks the tool and its inputs, and maps errors, exactly as the worker
does for HTTP servers (`session.call_tool`).

Every call needs `Authorization: Bearer $MCP_HOST_TOKEN`, the sandbox's own token.
Request and response bodies are never logged.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .session import McpServer, call_tool

log = logging.getLogger("agent_mcp_host")
MAX_BODY = 16 * 2**20
# The sandbox's egress proxy, passed on so the server's HTTP clients use it.
PROXY_SETTINGS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")


def server_from_env(environ: dict[str, str] | None = None) -> McpServer:
    env = os.environ if environ is None else environ
    command = json.loads(env["MCP_SERVER_COMMAND"])
    if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
        raise ValueError("MCP_SERVER_COMMAND must be a JSON list of strings")
    settings = json.loads(env.get("MCP_SERVER_ENV") or "{}")
    if not isinstance(settings, dict) or not all(isinstance(v, str) for v in settings.values()):
        raise ValueError("MCP_SERVER_ENV must be a JSON object of strings")
    proxy = {k: env[k] for k in PROXY_SETTINGS if env.get(k)}
    return McpServer(
        transport="stdio",
        command=tuple(command),
        env={**settings, **proxy},
        timeout_seconds=float(env.get("MCP_TIMEOUT_SECONDS", "60")),
    )


def make_handler(server: McpServer, token: str) -> type[BaseHTTPRequestHandler]:
    import anyio

    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-builder-mcp-host"
        sys_version = ""

        def log_message(self, *args: object) -> None:  # never bodies
            return

        def do_GET(self) -> None:
            if self.path != "/healthz":
                return self._json(404, {"error": "not found"})
            self._json(200, {"ok": True, "command": server.command[0]})

        def do_POST(self) -> None:
            if self.path != "/v1/call":
                return self._json(404, {"error": "not found"})
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                return self._json(401, {"error": "unauthorised"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._json(413, {"error": "request too large"})
            try:
                body = json.loads(self.rfile.read(length))
                kwargs = _call(body)
            except (ValueError, KeyError, TypeError) as exc:
                return self._json(400, {"error": f"bad request: {exc}"})
            result = anyio.run(lambda: call_tool(server, **kwargs))
            log.info("call %s: %s", kwargs["binding"], "ok" if result.get("ok") else "failed")
            self._json(200, result)

        def _json(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def _call(body: dict[str, Any]) -> dict[str, Any]:
    secret = body["credential"]
    if not isinstance(secret, dict) or secret.get("type") not in ("api_key", "oauth2", "basic"):
        raise ValueError("credential must be {type: api_key | oauth2 | basic, ...}")
    declared = body.get("declared") or []
    if not isinstance(declared, list) or not all(isinstance(d, str) for d in declared):
        raise ValueError("declared must list input names")
    arguments = body.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    prop = body.get("idempotency_prop")
    return {
        "binding": str(body["binding"]),
        "declared": declared,
        "idempotency_prop": str(prop) if prop else None,
        "arguments": arguments,
        "secret": secret,
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    token = os.environ["MCP_HOST_TOKEN"]
    if len(token) < 16:
        raise SystemExit("MCP_HOST_TOKEN must be at least 16 characters")
    server = server_from_env()
    host = os.environ.get("MCP_HOST_BIND", "0.0.0.0")  # noqa: S104 - its own container
    port = int(os.environ.get("MCP_HOST_PORT", "8484"))
    httpd = ThreadingHTTPServer((host, port), make_handler(server, token))
    log.info("MCP host for %s on %s:%s", server.command[0], host, port)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
