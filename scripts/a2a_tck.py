"""Run the A2A TCK against one agent on the local stack (ADR 0016 §10, #209).

    uv run python scripts/a2a_tck.py --agent customer-feedback-sentiment [--level must]

The TCK (a2aproject/a2a-tck, Apache-2.0, at a pinned tag) treats its target as an agent
at a host's root and can't send a token. So this starts a proxy on 127.0.0.1 that:
- maps the root onto the agent (`/.well-known/agent-card.json` and `POST /` to
  `/a2a/agents/{agent}/...`);
- adds an A2A token for the local dev seed user;
- rewrites the card's interface URL to the proxy, so the TCK's calls come back through
  it, with the token.

Everything else is forwarded as sent. It runs only against a gateway on loopback: the
seed's password is local-only. The TCK sends more than 120 requests a minute, the
gateway's default per caller, so start the gateway without that limit for the run:

    GATEWAY_CALLER_RPM=0 docker compose up -d --force-recreate gateway   # then without

The TCK is cloned into .a2a-tck/ (git-ignored) at TCK_TAG, and run with its own uv
project. docs/evals/a2a-tck.md has the result.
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
TCK_REPO = "https://github.com/a2aproject/a2a-tck.git"
TCK_TAG = "1.0.0.alpha3"
TCK_DIR = ROOT / ".a2a-tck"
EXPECTED = ROOT / "deploy" / "a2a" / "tck-expected-failures.txt"
KEYCLOAK = "http://127.0.0.1:8180/realms/agent-builder"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DROPPED = {"authorization", "content-length", "connection", "transfer-encoding", "host"}


class Tokens:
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
                        "client_id": "a2a-clients",
                        "username": self.user,
                        "password": f"{self.user}-local-only",
                        "scope": "openid",
                    },
                    timeout=30,
                )
                answer.raise_for_status()
                self.value, self.at = answer.json()["access_token"], time.time()
            return self.value


def proxy(gateway: str, agent: str, tokens: Tokens) -> ThreadingHTTPServer:
    base = f"{gateway}/a2a/agents/{agent}"

    class Forward(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _forward(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            path, _, query = self.path.partition("?")
            target = base + (path if path != "/" else "") + (f"?{query}" if query else "")
            headers = {k: v for k, v in self.headers.items() if k.lower() not in DROPPED}
            headers["Authorization"] = f"Bearer {tokens.get()}"
            with httpx.stream(
                self.command, target, headers=headers, content=body, timeout=300
            ) as answer:
                streaming = answer.headers.get("content-type", "").startswith("text/event-stream")
                self.send_response(answer.status_code)
                for key, value in answer.headers.items():
                    if key.lower() not in DROPPED | {"content-encoding"}:
                        self.send_header(key, value)
                if streaming:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for chunk in answer.iter_raw():
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    return
                content = answer.read()
                if path.endswith("/agent-card.json"):  # its calls come back through us
                    own = f"http://127.0.0.1:{self.server.server_address[1]}"
                    content = content.replace(base.encode(), own.encode())
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        do_POST = do_GET = do_DELETE = _forward

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Forward)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def tck() -> Path:
    if not TCK_DIR.exists():
        subprocess.run(  # noqa: S603 (a fixed command, no shell)
            [  # noqa: S607 (git and uv from PATH, as a developer runs them)
                "git",
                "clone",
                "--quiet",
                "--depth",
                "1",
                "--branch",
                TCK_TAG,
                TCK_REPO,
                str(TCK_DIR),
            ],
            check=True,
        )
    return TCK_DIR


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--gateway", default="http://127.0.0.1:8480")
    parser.add_argument("--agent", default="customer-feedback-sentiment")
    parser.add_argument("--user", default="alice", help="a local dev seed user")
    parser.add_argument("--level", choices=["must", "should", "may"])
    args, rest = parser.parse_known_args()
    if urlparse(args.gateway).hostname not in LOOPBACK:
        print("this runs only against a local gateway: it signs in with the dev seed")
        return 2
    server = proxy(args.gateway.rstrip("/"), args.agent, Tokens(args.user))
    host = f"http://127.0.0.1:{server.server_address[1]}"
    command = ["uv", "run", "--quiet", "python", "run_tck.py", "--sut-host", host,
               "--transport", "jsonrpc"]  # fmt: skip
    if args.level:
        command += ["--level", args.level]
    print(f"A2A TCK {TCK_TAG} against {args.agent} on {args.gateway} (through {host})")
    subprocess.run(command + rest, cwd=tck())  # noqa: S603 (a fixed command, no shell)
    server.shutdown()
    return judge(TCK_DIR / "reports" / "junitreport.xml")


def test_id(case: object) -> str:
    """pytest's ID from a JUnit case: `a.b.test_mod.TestClass` and a name become
    `a/b/test_mod.py::TestClass::name`."""
    parts = case.get("classname", "").split(".")  # type: ignore[attr-defined]
    classes = []
    while parts and parts[-1][:1].isupper():
        classes.insert(0, parts.pop())
    return "::".join(["/".join(parts) + ".py", *classes, case.get("name")])  # type: ignore[attr-defined]


def judge(report: Path) -> int:
    """Passes when the TCK's failures are exactly the expected ones (deploy/a2a)."""
    import xml.etree.ElementTree as ET  # the TCK's own report, written just now

    root = ET.parse(report).getroot()  # noqa: S314 (our own run's file)
    failed = {
        test_id(case)
        for case in root.iter("testcase")
        if case.find("failure") is not None or case.find("error") is not None
    }
    expected = {
        line.strip()
        for line in EXPECTED.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }
    new, fixed = sorted(failed - expected), sorted(expected - failed)
    ran = {test_id(c) for c in root.iter("testcase")}
    fixed = [f for f in fixed if f in ran]  # only those this level ran
    for name in new:
        print(f"UNEXPECTED FAILURE: {name}")
    for name in fixed:
        print(f"NOW PASSES (remove it from {EXPECTED.name}): {name}")
    print(f"{len(failed)} failed, all expected" if not new and not fixed else "")
    return 1 if new or fixed else 0


if __name__ == "__main__":
    sys.exit(main())
