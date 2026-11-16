"""A codec server, so authorised people can read encrypted payloads in the Temporal UI (#57).

Temporal stores only ciphertext. The web UI can show decoded payloads by calling
a *codec server*: `POST /decode` with `{"payloads": [...]}` in Temporal's JSON
form, answered with the decoded payloads in the same form.

* **Authenticated:** every request needs `Authorization: Bearer <token>`. The
  token is compared in constant time. `allow_anonymous` exists only for a laptop,
  and only when bound to 127.0.0.1.
* **Audited:** every request writes one JSON line to the `agent_worker.codec.audit`
  logger: time, path, client, namespace, payload count, and outcome (§17).
* **Decode only by default.** `/encode` is off unless explicitly enabled.
* **CORS** is limited to the configured UI origin.

    agent-worker codec-server --token "$CODEC_TOKEN" --ui-origin http://127.0.0.1:8080
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from google.protobuf import json_format
from temporalio.api.common.v1 import Payloads
from temporalio.converter import PayloadCodec

audit = logging.getLogger("agent_worker.codec.audit")
MAX_BODY = 8 * 1024 * 1024


class CodecServer:
    def __init__(
        self,
        codec: PayloadCodec,
        *,
        token: str | None,
        ui_origin: str = "http://127.0.0.1:8080",
        host: str = "127.0.0.1",
        port: int = 8081,
        allow_anonymous: bool = False,
        allow_encode: bool = False,
    ) -> None:
        if not token and not allow_anonymous:
            raise ValueError("a codec server needs a token (allow_anonymous is for localhost only)")
        if allow_anonymous and host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("allow_anonymous is only allowed when bound to localhost")
        self.codec = codec
        self.token = token
        self.ui_origin = ui_origin
        self.allow_encode = allow_encode
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.httpd = ThreadingHTTPServer((host, port), self._handler())

    @property
    def address(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> None:
        """Serve in background threads (tests, or embedding in a worker process)."""
        self._loop_thread.start()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def serve_forever(self) -> None:
        self._loop_thread.start()
        self.httpd.serve_forever()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.loop.call_soon_threadsafe(self.loop.stop)

    def _authorised(self, header: str | None) -> bool:
        if self.token is None:
            return True
        if not header or not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header.removeprefix("Bearer ").encode(), self.token.encode())

    def _run(self, path: str, payloads: Payloads) -> Payloads:
        method = self.codec.decode if path == "/decode" else self.codec.encode
        future = asyncio.run_coroutine_threadsafe(method(list(payloads.payloads)), self.loop)
        return Payloads(payloads=future.result(timeout=30))

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass  # the audit log below is the request log

            def _cors(self) -> None:
                self.send_header("Access-Control-Allow-Origin", server.ui_origin)
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                self.send_header(
                    "Access-Control-Allow-Headers", "Authorization, Content-Type, X-Namespace"
                )
                self.send_header("Access-Control-Allow-Credentials", "true")
                self.send_header("Vary", "Origin")

            def _reply(self, status: HTTPStatus, body: dict[str, Any] | None = None) -> None:
                data = json.dumps(body or {}).encode()
                self.send_response(status)
                self._cors()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _audit(self, outcome: str, count: int = 0) -> None:
                audit.info(
                    json.dumps(
                        {
                            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "path": self.path,
                            "client": self.client_address[0],
                            "namespace": self.headers.get("X-Namespace"),
                            "payloads": count,
                            "outcome": outcome,
                        }
                    )
                )

            def do_OPTIONS(self) -> None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self._cors()
                self.end_headers()

            def do_POST(self) -> None:
                if self.path not in ("/decode", "/encode") or (
                    self.path == "/encode" and not server.allow_encode
                ):
                    self._audit("not_found")
                    return self._reply(HTTPStatus.NOT_FOUND, {"error": "not found"})
                if not server._authorised(self.headers.get("Authorization")):
                    self._audit("denied")
                    return self._reply(HTTPStatus.UNAUTHORIZED, {"error": "unauthorised"})
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    self._audit("too_large")
                    return self._reply(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too large"})
                try:
                    request = json_format.Parse(self.rfile.read(length) or b"{}", Payloads())
                    result = server._run(self.path, request)
                except Exception as exc:
                    self._audit(f"error:{type(exc).__name__}")
                    return self._reply(HTTPStatus.BAD_REQUEST, {"error": type(exc).__name__})
                self._audit("ok", len(request.payloads))
                self._reply(HTTPStatus.OK, json_format.MessageToDict(result))

        return Handler
