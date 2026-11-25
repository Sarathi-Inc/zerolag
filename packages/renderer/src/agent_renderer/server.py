"""`agent-renderer`: the renderer service (ADR 0019 §6, #246).

`POST /render` with `Authorization: Bearer <RENDERER_TOKEN>` and a JSON body
`{template, data, max_pages?, max_bytes?}` answers the PDF (`application/pdf`, with
`X-Pages`), or a JSON error:

| Status | When | Retry? |
| --- | --- | --- |
| 401 | no or wrong token | no |
| 413 | the request is too big | no |
| 422 | the template, data or PDF is outside the limits | no |
| 503 | busy: at the concurrency limit | yes |
| 504 | the render took too long | no |

`GET /healthz` answers 200. Only the workers reach it. It reaches nothing.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .render import (
    MAX_DATA_BYTES,
    MAX_PAGES,
    MAX_PDF_BYTES,
    MAX_TEMPLATE_BYTES,
    RenderRefused,
    RenderTimedOut,
    render_bounded,
)

log = logging.getLogger("agent_renderer")
MAX_REQUEST_BYTES = MAX_TEMPLATE_BYTES + MAX_DATA_BYTES + 10_000


def make_handler(token: str, *, concurrency: int = 4, timeout: float = 30.0):  # type: ignore[no-untyped-def]
    slots = threading.BoundedSemaphore(concurrency)

    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-renderer"
        sys_version = ""

        def log_message(self, fmt, *args):  # type: ignore[no-untyped-def]
            log.info("%s %s", self.command, fmt % args)

        def _json(self, status: int, code: str, message: str, retryable: bool = False) -> None:
            body = json.dumps(
                {"error": {"code": code, "message": message, "retryable": retryable}}
            ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/healthz":
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._json(404, "not_found", "no such route")

        def do_POST(self) -> None:
            if self.path != "/render":
                return self._json(404, "not_found", "no such route")
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                return self._json(401, "not_authenticated", "the renderer needs its token")
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_REQUEST_BYTES:
                return self._json(413, "invalid_input", f"at most {MAX_REQUEST_BYTES} bytes")
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
                template, data = body["template"], body.get("data") or {}
                if not isinstance(template, str) or not isinstance(data, dict):
                    raise TypeError
                max_pages = min(int(body.get("max_pages") or MAX_PAGES), MAX_PAGES)
                max_bytes = min(int(body.get("max_bytes") or MAX_PDF_BYTES), MAX_PDF_BYTES)
            except (ValueError, KeyError, TypeError):
                return self._json(422, "invalid_input", "the body is {template, data}")
            if not slots.acquire(blocking=False):
                return self._json(503, "unavailable", "the renderer is busy", retryable=True)
            try:
                done = render_bounded(template, data, max_pages=max_pages,
                                      max_bytes=max_bytes, timeout=timeout)  # fmt: skip
            except RenderRefused as exc:
                return self._json(422, "invalid_input", str(exc))
            except RenderTimedOut as exc:
                return self._json(504, "limit_reached", str(exc))
            except Exception as exc:
                log.exception("render failed")
                return self._json(500, "internal_error", str(exc)[:300], retryable=True)
            finally:
                slots.release()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(done.pdf)))
            self.send_header("X-Pages", str(done.pages))
            self.send_header("X-Refused-Resources", str(len(done.refused)))
            self.end_headers()
            self.wfile.write(done.pdf)
            return None

    return Handler


def serve(host: str, port: int, token: str, **kw) -> ThreadingHTTPServer:  # type: ignore[no-untyped-def]
    return ThreadingHTTPServer((host, port), make_handler(token, **kw))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("RENDERER_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("RENDERER_TOKEN must be set (at least 16 characters)")
    host = os.environ.get("RENDERER_HOST", "0.0.0.0")  # noqa: S104 - its own network only
    port = int(os.environ.get("RENDERER_PORT", "8090"))
    server = serve(host, port, token,
                   concurrency=int(os.environ.get("RENDERER_CONCURRENCY", "4")))  # fmt: skip
    log.info("renderer listening on %s:%d", host, port)
    server.serve_forever()
