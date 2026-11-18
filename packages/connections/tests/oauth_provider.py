"""A small OAuth2 provider for the tests: authorisation codes with PKCE, rotating refresh
tokens, revocation, and switches for refusing or failing."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLIENT_ID, CLIENT_SECRET = "agent-builder-test", "client-secret-test"


class Provider:
    def __init__(self) -> None:
        self.codes: dict[str, dict[str, str]] = {}
        self.refresh_tokens: set[str] = set()
        self.access_tokens: set[str] = set()
        self.revoked: list[tuple[str, str]] = []
        self.refresh_calls = 0
        self.mode = "ok"  # ok | refuse | refuse_200 (Slack, GitHub) | down
        self.expires_in = 3600
        self.gate: threading.Event | None = None  # when set, refreshes wait for it
        self.counter = 0
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def authorize(self, authorization_url: str) -> tuple[str, str]:
        """What the user's browser and the provider do: returns (code, state)."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(authorization_url).query))
        assert query["client_id"] == CLIENT_ID
        assert query["code_challenge_method"] == "S256"
        with self.lock:
            self.counter += 1
            code = f"code-{self.counter}"
        self.codes[code] = query
        return code, query["state"]

    def _issue(self) -> dict:
        with self.lock:
            self.counter += 1
            n = self.counter
        access, refresh = f"access-{n}", f"refresh-{n}"
        self.access_tokens.add(access)
        self.refresh_tokens.add(refresh)
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": self.expires_in,
            "scope": "mail.read mail.send",
        }

    def _handler(self):
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                form = dict(urllib.parse.parse_qsl(self.rfile.read(length).decode()))
                if (form.get("client_id"), form.get("client_secret")) != (CLIENT_ID, CLIENT_SECRET):
                    return self.reply(401, {"error": "invalid_client"})
                if self.path == "/revoke":
                    provider.revoked.append((form["token_type_hint"], form["token"]))
                    return self.reply(200, {})
                grant = form.get("grant_type")
                if grant == "authorization_code":
                    request = provider.codes.pop(form.get("code", ""), None)
                    verifier = form.get("code_verifier", "")
                    challenge = (
                        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                        .rstrip(b"=")
                        .decode()
                    )
                    if (
                        request is None
                        or request["code_challenge"] != challenge
                        or request["redirect_uri"] != form.get("redirect_uri")
                    ):
                        return self.reply(400, {"error": "invalid_grant"})
                    return self.reply(200, provider._issue())
                if grant == "refresh_token":
                    with provider.lock:
                        provider.refresh_calls += 1
                    if provider.gate is not None:
                        provider.gate.wait(10)
                    if provider.mode == "down":
                        return self.reply(503, {"error": "temporarily_unavailable"})
                    token = form.get("refresh_token")
                    if provider.mode == "refuse_200":
                        return self.reply(200, {"ok": False, "error": "invalid_refresh_token"})
                    if provider.mode == "refuse" or token not in provider.refresh_tokens:
                        return self.reply(400, {"error": "invalid_grant"})
                    provider.refresh_tokens.discard(token)  # rotating refresh tokens
                    return self.reply(200, provider._issue())
                return self.reply(400, {"error": "unsupported_grant_type"})

        return Handler

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
