"""The public agent proxy `/agents/<slug>/…`: what it forwards, what it strips, its limits,
and that it streams (SSE for MCP) instead of buffering."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_runtime_deploy import login, public_client, ready_project

from zerolag.runtime.models import AgentRuntime

NOT_DEPLOYED = {"detail": "No agent is deployed at this address."}
NOT_RUNNING = {"detail": "This agent isn't running right now."}


class Agent:
    """Stands in for the agent container's HTTP side: records each request it gets and
    answers with `respond(request)`."""

    def __init__(self, respond=None) -> None:
        self.seen: list[httpx.Request] = []
        self.bodies: list[bytes] = []
        self.respond = respond or (lambda r: httpx.Response(200, json={"ok": True}))

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        self.bodies.append(await request.aread())
        response = self.respond(request)
        if response.is_stream_consumed:  # a real container's body always streams in
            return httpx.Response(
                response.status_code, headers=response.headers, stream=_Body(response.content)
            )
        return response


class _Body(httpx.AsyncByteStream):
    def __init__(self, content: bytes) -> None:
        self.content = content

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.content


@pytest.fixture
async def agent(app, fake_target) -> AsyncIterator[Agent]:
    """A deployed agent at /agents/echo whose container is `Agent`."""
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    async with app.state.sessionmaker() as s:
        s.add(
            AgentRuntime(
                project_id=pid,
                owner_id=owner,
                slug="echo",
                deployed_container="zl-deployed-echo",
                deployed_status="running",
            )
        )
        await s.commit()
    fake = Agent()
    real_http = app.state.agent_http
    app.state.agent_http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    yield fake
    await app.state.agent_http.aclose()
    app.state.agent_http = real_http
    await c.aclose()


async def test_forwards_method_path_query_body_and_allowed_headers(app, agent):
    async with public_client(app) as pub:
        pub.cookies.set("zerolag_session", "secret-session")
        r = await pub.post(
            "/agents/echo/v1/runs?limit=5&x=a%20b",
            content=b'{"input": "hi"}',
            headers={
                "Authorization": "Bearer k",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Mcp-Session-Id": "sess-1",
                "Mcp-Protocol-Version": "2025-06-18",
                "Last-Event-ID": "7",
                "X-Forwarded-For": "1.2.3.4",
                "X-Custom": "nope",
            },
        )
    assert r.status_code == 200 and r.json() == {"ok": True}
    [req] = agent.seen
    assert req.method == "POST"
    assert str(req.url) == "http://zl-deployed-echo:8000/v1/runs?limit=5&x=a%20b"
    assert agent.bodies == [b'{"input": "hi"}']
    sent = {k.lower() for k in req.headers}
    for name, value in [
        ("authorization", "Bearer k"),
        ("content-type", "application/json"),
        ("accept", "application/json, text/event-stream"),
        ("mcp-session-id", "sess-1"),
        ("mcp-protocol-version", "2025-06-18"),
        ("last-event-id", "7"),
    ]:
        assert req.headers[name] == value
    # Never Zerolag's cookies, nor anything outside the allowlist.
    assert {"cookie", "x-forwarded-for", "x-custom"}.isdisjoint(sent)
    assert req.url.host == "zl-deployed-echo"


async def test_strips_hop_by_hop_headers_and_cookies(app, agent):
    agent.respond = lambda r: httpx.Response(
        200,
        content=b"ok",
        headers={
            "Content-Type": "text/plain",
            "Mcp-Session-Id": "sess-2",
            "Set-Cookie": "zerolag_session=evil; Path=/",
            "Connection": "keep-alive, x-thing",
            "Keep-Alive": "timeout=5",
            "Upgrade": "h2c",
            "X-Agent": "kept",
            "X-Thing": "named in Connection",
        },
    )
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/mcp")
    assert r.status_code == 200 and r.text == "ok"
    assert r.headers["mcp-session-id"] == "sess-2"  # round-trips to the client
    assert r.headers["x-agent"] == "kept"
    for name in ("set-cookie", "connection", "keep-alive", "upgrade", "x-thing"):
        assert name not in r.headers
    assert not pub.cookies


async def test_the_agents_status_and_body_pass_through(app, agent):
    agent.respond = lambda r: httpx.Response(418, json={"detail": "teapot"})
    async with public_client(app) as pub:
        r = await pub.delete("/agents/echo/v1/things/1")
    assert r.status_code == 418 and r.json() == {"detail": "teapot"}
    assert agent.seen[0].method == "DELETE"


async def test_body_over_1mb_is_413(app, agent):
    async with public_client(app) as pub:
        big = await pub.post("/agents/echo/v1/runs", content=b"x" * (1024 * 1024 + 1))
        ok = await pub.post("/agents/echo/v1/runs", content=b"x" * (1024 * 1024))

        async def chunks():  # no content-length: counted as it streams in
            for _ in range(5):
                yield b"x" * (300 * 1024)

        streamed = await pub.post("/agents/echo/v1/runs", content=chunks())
    assert big.status_code == 413
    assert ok.status_code == 200
    assert streamed.status_code == 413
    assert len(agent.seen) == 1  # the oversized ones never reached the agent


@pytest.mark.parametrize(
    "path",
    [
        "/agents/nobody/v1/runs",
        "/agents/NOT_A_SLUG/v1/runs",
        "/agents/echo/%2e%2e/other/v1/runs",
        "/agents/echo/v1/%2e%2e/%2e%2e/x",
        "/agents/echo/v1//runs",
        "/agents/echo/%2e/v1",
        "/agents/echo/a%5cb",
        "/agents/echo/http:%2f%2fevil.example/x",
    ],
)
async def test_unknown_slugs_and_escaping_paths_are_404(app, agent, path):
    async with public_client(app) as pub:
        r = await pub.get(path)
    assert r.status_code == 404 and r.json() == NOT_DEPLOYED
    assert agent.seen == []


async def test_root_and_trailing_slash(app, agent):
    async with public_client(app) as pub:
        assert (await pub.get("/agents/echo")).status_code == 200
        assert (await pub.get("/agents/echo/v1/runs/")).status_code == 200
    assert [r.url.path for r in agent.seen] == ["/", "/v1/runs/"]


async def test_not_running_is_503_and_timeout_is_504(app, agent):
    def down(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("gone", request=r)

    agent.respond = down
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/health")
        assert r.status_code == 503 and r.json() == NOT_RUNNING

        def slow(r: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=r)

        agent.respond = slow
        r = await pub.get("/agents/echo/health")
        assert r.status_code == 504


async def test_stopped_and_never_deployed_are_404(app, agent):
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentRuntime, (await _echo_id(app)))
        row.deployed_status = "stopped"
        await s.commit()
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/health")
    assert r.status_code == 404 and r.json() == NOT_DEPLOYED


async def _echo_id(app) -> str:
    async with app.state.sessionmaker() as s:
        return await s.scalar(select(AgentRuntime.id).where(AgentRuntime.slug == "echo"))


class Gated(httpx.AsyncByteStream):
    """An SSE body that sends its first event, then waits to be released."""

    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'event: message\ndata: {"first": true}\n\n'
        await self.release.wait()
        yield b'event: message\ndata: {"second": true}\n\n'


async def test_sse_is_streamed_not_buffered(app, agent):
    """Review Focus 4: the first event reaches the client while the agent's stream is
    still open (a buffering proxy would wait for the end and time out here)."""
    gated = Gated()
    agent.respond = lambda r: httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream", "Mcp-Session-Id": "sess-3"},
        stream=gated,
    )
    sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    done = asyncio.Event()
    request_sent = False

    async def receive() -> dict[str, Any]:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        await sent.put(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/agents/echo/mcp",
        "raw_path": b"/agents/echo/mcp",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"test"),
            (b"accept", b"text/event-stream"),
            (b"mcp-session-id", b"sess-3"),
        ],
        "client": ("1.2.3.4", 1234),
        "server": ("test", 80),
    }
    call = asyncio.create_task(app(scope, receive, send))
    start = await asyncio.wait_for(sent.get(), 5)
    assert start["type"] == "http.response.start" and start["status"] == 200
    headers = dict(start["headers"])
    assert headers[b"content-type"].startswith(b"text/event-stream")
    assert headers[b"mcp-session-id"] == b"sess-3"
    first = await asyncio.wait_for(sent.get(), 5)
    assert b'"first"' in first["body"] and first.get("more_body")
    assert not gated.release.is_set()  # the agent's stream is still open
    gated.release.set()
    rest = b""
    while True:
        m = await asyncio.wait_for(sent.get(), 5)
        rest += m.get("body", b"")
        if not m.get("more_body"):
            break
    assert b'"second"' in rest
    done.set()
    await asyncio.wait_for(call, 5)
    assert agent.seen[0].headers["mcp-session-id"] == "sess-3"
