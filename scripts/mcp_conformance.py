"""Run the MCP conformance suite against the local stack's /mcp (ADR 0015 §8, #192).

    uv run python scripts/mcp_conformance.py

The suite (`@modelcontextprotocol/conformance`, MIT, run with npx at a pinned version)
can't send a token, so this starts a small proxy on 127.0.0.1 that adds one for the
local dev seed user and forwards everything else as sent, Host and Origin included.
It runs only against a gateway on loopback: the seed's password is local-only.

The suite sends far more than 120 requests a minute, the gateway's default per-caller
limit, so start the gateway without it for the run:

    GATEWAY_CALLER_RPM=0 docker compose up -d --force-recreate gateway    # then without

The run passes when every failure is in deploy/mcp/conformance-baseline.yml and every
entry there still fails (the CLI's own rule): docs/evals/mcp-conformance.md has the result.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parents[1]
SUITE = "@modelcontextprotocol/conformance@0.2.0-alpha.12"
BASELINE = ROOT / "deploy" / "mcp" / "conformance-baseline.yml"
KEYCLOAK = "http://127.0.0.1:8180/realms/agent-builder"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DROPPED = {"authorization", "content-length", "connection", "transfer-encoding"}


class Tokens:
    """An MCP token for the seed user, renewed before it expires."""

    def __init__(self, user: str) -> None:
        self.user, self.value, self.at = user, "", 0.0
        self.lock = threading.Lock()

    def get(self) -> str:
        with self.lock:
            if time.time() - self.at > 120:
                answer = httpx.post(
                    f"{KEYCLOAK}/protocol/openid-connect/token",
                    data={
                        "grant_type": "password",
                        "client_id": "mcp-clients",
                        "username": self.user,
                        "password": f"{self.user}-local-only",
                        "scope": "openid",
                    },
                )
                answer.raise_for_status()
                self.value, self.at = answer.json()["access_token"], time.time()
            return self.value


def proxy(upstream: str, tokens: Tokens) -> ThreadingHTTPServer:
    class Forward(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _forward(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            headers = {k: v for k, v in self.headers.items() if k.lower() not in DROPPED}
            headers["Authorization"] = f"Bearer {tokens.get()}"
            answer = httpx.request(
                self.command, upstream + self.path, headers=headers, content=body, timeout=120
            )
            self.send_response(answer.status_code)
            for key, value in answer.headers.items():
                if key.lower() not in DROPPED | {"content-encoding"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(answer.content)))
            self.end_headers()
            self.wfile.write(answer.content)

        do_POST = do_GET = do_DELETE = _forward

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Forward)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--gateway", default="http://127.0.0.1:8480")
    parser.add_argument("--user", default="alice", help="a local dev seed user")
    parser.add_argument("--output", default=str(ROOT / ".conformance-results"))
    args = parser.parse_args()
    if urlparse(args.gateway).hostname not in LOOPBACK:
        print("this runs only against a local gateway: it signs in with the dev seed")
        return 2
    server = proxy(args.gateway.rstrip("/"), Tokens(args.user))
    url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    command = [
        "npx", "-y", SUITE, "server",
        "--url", url,
        "--requirements", "2026-07-28",
        "--expected-failures", str(BASELINE),
        "-o", args.output,
    ]  # fmt: skip
    print(f"running {SUITE} against {args.gateway}/mcp (through {url})")
    done = subprocess.run(command, cwd=ROOT)  # noqa: S603 (a fixed command, no shell)
    server.shutdown()
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
