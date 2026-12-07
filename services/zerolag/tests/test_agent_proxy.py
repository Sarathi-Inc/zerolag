"""The public agent proxy `/agents/<slug>/…`: what it forwards, what it strips, its limits,
and that it streams (SSE for MCP) instead of buffering."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_runtime_deploy import login, public_client, ready_project

from zerolag.runtime import proxy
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
    app.state.proxy_http = proxy.make_client(httpx.MockTransport(fake.handle))
    yield fake
    await proxy.shutdown(app)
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
                "A2A-Version": "1.0",
                "A2A-Extensions": "https://example.com/ext",
                "X-A2A-Extensions": "https://example.com/old",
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
        ("a2a-version", "1.0"),
        ("a2a-extensions", "https://example.com/ext"),
        ("x-a2a-extensions", "https://example.com/old"),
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
    assert "x-agent" not in r.headers  # not on the allowlist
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
        "/agents/echo/%252e%252e/x",
        "/agents/echo/v1/%252e",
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
    assert headers[b"x-accel-buffering"] == b"no"  # nginx in front must not buffer it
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


# --- responses are defused: they are served on Zerolag's origin ----------------------------

SECURITY = {
    "content-security-policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
}


async def test_every_response_is_sandboxed(app, agent):
    agent.respond = lambda r: httpx.Response(
        200,
        content=b"{}",
        headers={
            "Content-Type": "application/json",
            "Content-Security-Policy": "default-src *",
            "Content-Security-Policy-Report-Only": "default-src *",
            "X-Content-Type-Options": "sniff-please",
            "Referrer-Policy": "unsafe-url",
            "Cross-Origin-Resource-Policy": "cross-origin",
        },
    )
    async with public_client(app) as pub:
        ok = await pub.get("/agents/echo/v1/runs")
        agent.respond = lambda r: httpx.Response(500, content=b"boom")
        err = await pub.get("/agents/echo/v1/runs")
    for r in (ok, err):
        for name, value in SECURITY.items():
            assert r.headers.get_list(name) == [value], (name, r.headers.get_list(name))
    assert "content-security-policy-report-only" not in ok.headers
    assert ok.headers["content-type"] == "application/json"
    assert err.headers["content-type"] == "application/octet-stream"  # none sent: never sniffed


@pytest.mark.parametrize(
    "sent", ["text/html", "text/HTML; charset=utf-8", "application/xhtml+xml", "image/svg+xml"]
)
async def test_documents_are_served_as_plain_text(app, agent, sent):
    agent.respond = lambda r: httpx.Response(
        200, content=b"<script>steal()</script>", headers={"Content-Type": sent}
    )
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/page")
    assert r.headers["content-type"] == "text/plain; charset=utf-8"
    assert r.text == "<script>steal()</script>"  # the bytes are untouched, just inert


async def test_headers_that_act_on_the_origin_are_dropped(app, agent):
    agent.respond = lambda r: httpx.Response(
        200,
        content=b"ok",
        headers={
            "Content-Type": "text/plain",
            "Service-Worker-Allowed": "/",
            "Clear-Site-Data": '"*"',
            "Refresh": "0; url=http://evil.example",
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Allow-Origin": "http://evil.example",
            "Date": "Mon, 01 Jan 2001 00:00:00 GMT",
            "Server": "agent/1.0",
            "Set-Cookie2": "a=b",
        },
    )
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/x")
    for name in (
        "service-worker-allowed",
        "clear-site-data",
        "refresh",
        "access-control-allow-credentials",
        "set-cookie2",
        "server",
    ):
        assert name not in r.headers, name
    assert "2001" not in r.headers.get("date", "")
    # Level 1 agents are called server-to-server: no CORS header of the agent's gets out.
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize(
    ("location", "kept"),
    [
        ("/agents/echo/v1/runs/1", True),
        ("/agents/echo/v1/runs?page=2", True),
        ("/v1/runs/1", False),
        ("http://evil.example/", False),
        ("//evil.example/x", False),
        ("/agents/other/v1", False),
        ("/agents/echo/../other/v1", False),
        ("/agents/echo//evil.example", False),
        ("/agents/echo/a\\b", False),
        ("runs/1", False),
        ("/agents/echo/%2e%2e/%2e%2e/api/auth/me", False),
        ("/agents/echo/.%2E/x", False),
        ("/agents/echo/.\t./x", False),
        ("/agents/echo/x y", False),
        ("/agents/echo/..#", False),
        ("//evil", False),
        ("https://evil", False),
        ("/agents/echo", False),
    ],
)
async def test_redirects_stay_inside_the_agent(app, agent, location, kept):
    agent.respond = lambda r: httpx.Response(303, headers={"Location": location})
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/v1/runs")
    # httpx itself refuses a few unparseable Locations (a 503 then); none ever passes.
    assert r.status_code == 303 if kept else r.status_code in (303, 503)
    assert (r.headers.get("location") == location) is kept
    if not kept:
        assert "location" not in r.headers


async def test_agent_cookies_never_reach_another_caller(app, agent):
    agent.respond = lambda r: httpx.Response(
        200, content=b"ok", headers={"Set-Cookie": "agent_session=caller-one; Path=/"}
    )
    async with public_client(app) as one, public_client(app) as two:
        await one.get("/agents/echo/login")
        await two.get("/agents/echo/v1/runs")
    assert [r.headers.get("cookie") for r in agent.seen] == [None, None]
    assert not proxy._client(app).cookies


async def test_the_proxy_has_its_own_client(app, fake_target):
    proxy.init_state(app)
    client = proxy._client(app)
    assert client is not app.state.agent_http  # its own pool, apart from Zerolag's calls
    assert proxy._client(app) is client
    await proxy.shutdown(app)
    assert app.state.proxy_http is None
    default = proxy.make_client()  # production: a pool of its own with its own limits
    assert default._trust_env is False
    default.cookies.extract_cookies(
        httpx.Response(
            200,
            headers={"Set-Cookie": "a=b; Path=/"},
            request=httpx.Request("GET", "http://zl-deployed-x:8000/"),
        )
    )
    assert not default.cookies
    await default.aclose()


async def test_too_many_requests_in_flight_is_429(app, agent):
    app.state.proxy_in_flight["echo"] = proxy.MAX_IN_FLIGHT
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/v1/runs")
        assert r.status_code == 429
        assert r.json() == {"detail": "This agent is busy — try again shortly."}
        app.state.proxy_in_flight.clear()
        assert (await pub.get("/agents/echo/v1/runs")).status_code == 200

        def down(r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("gone", request=r)

        agent.respond = down
        assert (await pub.get("/agents/echo/v1/runs")).status_code == 503
    assert app.state.proxy_in_flight == {}  # every slot was given back
    assert agent.seen and len(agent.seen) == 2


async def test_a_body_that_trickles_in_is_408(app, agent, monkeypatch):
    monkeypatch.setattr(proxy, "BODY_TIMEOUT_S", 0.1)

    async def slow():
        yield b"{"
        await asyncio.sleep(0.5)
        yield b"}"

    async with public_client(app) as pub:
        r = await pub.post("/agents/echo/v1/runs", content=slow())
    assert r.status_code == 408
    assert agent.seen == []


# --- allowlists ----------------------------------------------------------------------------


async def test_only_allowlisted_headers_pass(app, agent):
    passed = {
        "Content-Length": "2",
        "ETag": '"v1"',
        "Last-Modified": "Wed, 21 Oct 2015 07:28:00 GMT",
        "Vary": "Accept",
        "Mcp-Session-Id": "s",
        "WWW-Authenticate": "Bearer",
        "Retry-After": "5",
        "A2A-Version": "1.0",
        "A2A-Extensions": "https://example.com/ext",
    }
    dropped = {
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "NEL": "{}",
        "Report-To": "{}",
        "Reporting-Endpoints": "a=https://evil.example",
        "Alt-Svc": 'h3=":443"',
        "Accept-CH": "Sec-CH-UA",
        "Critical-CH": "Sec-CH-UA",
        "Link": "<https://evil.example/x.css>; rel=stylesheet",
        "Content-Disposition": "attachment; filename=a.html",
        "Refresh": "0",
        "Set-Cookie": "a=b",
        "Service-Worker-Allowed": "/",
        "Clear-Site-Data": '"*"',
        "Permissions-Policy": "camera=*",
        "X-Frame-Options": "ALLOWALL",
        "Origin-Agent-Cluster": "?0",
        "Timing-Allow-Origin": "*",
        "X-Agent": "1",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Expose-Headers": "Mcp-Session-Id",
        "Access-Control-Allow-Headers": "*",
    }
    agent.respond = lambda r: httpx.Response(
        200, content=b"ok", headers={"Content-Type": "text/plain", **passed, **dropped}
    )
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/x")
    for name, value in passed.items():
        assert r.headers.get(name) == value, name
    for name in dropped:
        assert name.lower() not in r.headers, name


async def test_no_answer_is_ever_shared_cached(app, agent):
    agent.respond = lambda r: httpx.Response(
        200, content=b"{}", headers={"Content-Type": "application/json", "Cache-Control": "public"}
    )
    async with public_client(app) as pub:
        keyed = await pub.get("/agents/echo/v1/runs", headers={"Authorization": "Bearer k"})
        anonymous = await pub.get("/agents/echo/.well-known/agent-card.json")
    assert keyed.headers.get_list("cache-control") == ["private, no-store"]
    assert anonymous.headers.get_list("cache-control") == ["private, no-store"]


@pytest.mark.parametrize(
    "sent",
    [
        'Basic realm="Zerolag"',
        'Digest realm="z", nonce="abc", qop="auth"',
        "Negotiate",
        "NTLM",
        "Bearer, Basic",
        'Bearer realm="agent", error="invalid_token"',
        "Bearer",
    ],
)
async def test_auth_challenges_are_always_plain_bearer(app, agent, sent):
    """A Basic/Digest/Negotiate/NTLM challenge would make a browser prompt for credentials
    on Zerolag's origin: whatever the agent sends, the caller sees `Bearer`."""
    agent.respond = lambda r: httpx.Response(
        401, content=b"{}", headers={"Content-Type": "application/json", "WWW-Authenticate": sent}
    )
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/v1/runs")
    assert r.status_code == 401
    assert r.headers.get_list("www-authenticate") == ["Bearer"]


async def test_no_challenge_is_made_up(app, agent):
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/v1/runs")
    assert "www-authenticate" not in r.headers


def test_content_length_goes_when_the_body_is_chunked():
    """RFC 9112 6.3: transfer-encoding overrides content-length, so the stale length is
    never relayed."""
    chunked = httpx.Response(
        200, headers=[("transfer-encoding", "chunked"), ("content-length", "5")]
    )
    sized = httpx.Response(200, headers=[("content-length", "5")])
    assert b"content-length" not in dict(proxy._response_headers(chunked, "echo"))
    assert dict(proxy._response_headers(sized, "echo"))[b"content-length"] == b"5"


@pytest.mark.parametrize(
    "sent",
    [["application/octet-stream"], ["application/octet-stream; charset=utf-8"], []],
)
async def test_binary_answers_download_instead_of_rendering(app, agent, sent):
    agent.respond = lambda r: httpx.Response(
        200, content=b"\x00\x01", headers=[("content-type", v) for v in sent]
    )
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/x")
    assert r.headers["content-type"].split(";")[0] == "application/octet-stream"
    assert r.headers.get_list("content-disposition") == ['attachment; filename="response.bin"']


async def test_only_event_streams_turn_off_proxy_buffering(app, agent):
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/x")
    assert "x-accel-buffering" not in r.headers
    assert "content-disposition" not in r.headers


@pytest.mark.parametrize(
    ("sent", "served"),
    [
        (["application/json"], "application/json"),
        (["application/json; charset=UTF-8"], "application/json; charset=utf-8"),
        (["application/problem+json"], "application/problem+json"),
        (["text/event-stream"], "text/event-stream"),
        (["text/plain; charset=iso-8859-1"], "text/plain"),
        (["text/plain; charset=utf-7"], "text/plain"),
        (['text/plain; charset="UTF-8"'], "text/plain; charset=utf-8"),
        (['application/json; x="; charset=utf-7"'], "application/json"),
        (['application/json; x="a; charset=utf-8"'], "application/json"),
        (["application/json; charset=utf-8; charset=utf-7"], "application/json"),
        (["application/octet-stream"], "application/octet-stream"),
        ([], "application/octet-stream"),
        (["text/plain, text/html"], "text/plain; charset=utf-8"),
        (["text/html,"], "text/plain; charset=utf-8"),
        (['text/plain;x=";", text/html'], "text/plain; charset=utf-8"),
        (["text/plain", "text/html"], "text/plain; charset=utf-8"),
        (["application/xml"], "text/plain; charset=utf-8"),
        (["text/xml"], "text/plain; charset=utf-8"),
        (["multipart/x-mixed-replace; boundary=x"], "text/plain; charset=utf-8"),
        (["application/pdf"], "text/plain; charset=utf-8"),
        (["text/html"], "text/plain; charset=utf-8"),
        (["application/javascript"], "text/plain; charset=utf-8"),
        (['application/json; charset="x"; y'], "application/json"),
    ],
)
async def test_content_types_are_allowlisted(app, agent, sent, served):
    agent.respond = lambda r: httpx.Response(
        200, content=b"x", headers=[("content-type", v) for v in sent]
    )
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/x")
    assert r.headers.get_list("content-type") == [served]


async def test_odd_header_bytes_never_leak_a_slot(app, agent):
    agent.respond = lambda r: httpx.Response(
        200,
        content=b"ok",
        headers=[(b"etag", "€".encode()), (b"x-a", "€".encode()), (b"vary", b"Accept")],
    )
    async with public_client(app) as pub:
        for _ in range(proxy.MAX_IN_FLIGHT + 1):
            r = await pub.get("/agents/echo/x")
            assert r.status_code == 200
            assert "etag" not in r.headers and r.headers["vary"] == "Accept"
    assert app.state.proxy_in_flight == {}


async def test_a_header_failure_gives_the_slot_back(app, agent, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(proxy, "_response_headers", broken)
    async with public_client(app) as pub:
        with pytest.raises(RuntimeError):
            await pub.get("/agents/echo/x")
    assert app.state.proxy_in_flight == {}


@pytest.mark.parametrize("case", ["unknown", "too_large", "busy", "down"])
async def test_zerolags_own_errors_are_sandboxed_too(app, agent, case):
    async with public_client(app) as pub:
        if case == "unknown":
            r = await pub.get("/agents/nobody/x")
        elif case == "too_large":
            r = await pub.post("/agents/echo/x", content=b"x" * (1024 * 1024 + 1))
        elif case == "busy":
            app.state.proxy_in_flight["echo"] = proxy.MAX_IN_FLIGHT
            r = await pub.get("/agents/echo/x")
            app.state.proxy_in_flight.clear()
        else:

            def down(req: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("gone", request=req)

            agent.respond = down
            r = await pub.get("/agents/echo/x")
    assert r.status_code in (404, 413, 429, 503)
    for name, value in SECURITY.items():
        assert r.headers.get(name) == value, name


# --- long-running agents: task bodies and event streams --------------------------------------


async def test_a_task_body_may_be_larger_than_a_run_body(app, agent):
    body = b"x" * (1536 * 1024)  # 1.5 MB
    async with public_client(app) as pub:
        task = await pub.post("/agents/echo/v1/tasks", content=body)
        run = await pub.post("/agents/echo/v1/runs", content=body)
        read = await pub.put("/agents/echo/v1/tasks", content=body)  # only POST creates
        over = await pub.post("/agents/echo/v1/tasks", content=b"x" * (proxy.MAX_TASK_BODY + 1))
        edge = await pub.post("/agents/echo/v1/tasks/", content=b"x" * proxy.MAX_TASK_BODY)
    assert proxy.MAX_TASK_BODY == 2 * 1024 * 1024 + 64 * 1024
    assert task.status_code == 200 and edge.status_code == 200
    assert run.status_code == 413 and run.json() == {
        "detail": "The request body is larger than 1 MB."
    }
    assert read.status_code == 413
    assert over.status_code == 413
    assert over.json() == {"detail": "The request body is larger than 2 MB."}
    assert [len(b) for b in agent.bodies] == [len(body), proxy.MAX_TASK_BODY]


class Ticking(httpx.AsyncByteStream):
    """An SSE body: keep-alive comments every `every` seconds for `ticks` ticks, then an
    event; waits for `release` first when given."""

    def __init__(self, ticks: int, every: float, release: asyncio.Event | None = None) -> None:
        self.ticks, self.every, self.release = ticks, every, release
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self.release is not None:
            await self.release.wait()
        for _ in range(self.ticks):
            yield b": keep-alive\n\n"
            await asyncio.sleep(self.every)
        yield b'event: status\ndata: {"status": "succeeded"}\n\n'

    async def aclose(self) -> None:
        self.closed = True


async def _call(app, path: str) -> tuple[asyncio.Task, asyncio.Queue, asyncio.Event]:
    """Call the app straight over ASGI (httpx's ASGI transport would buffer the body)."""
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

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test"), (b"accept", b"text/event-stream")],
        "client": ("1.2.3.4", 1234),
        "server": ("test", 80),
    }
    return asyncio.create_task(app(scope, receive, sent.put)), sent, done


async def _body(sent: asyncio.Queue) -> bytes:
    out = b""
    while True:
        m = await asyncio.wait_for(sent.get(), 5)
        out += m.get("body", b"")
        if not m.get("more_body"):
            return out


def _sse(stream: httpx.AsyncByteStream):
    return lambda r: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, stream=stream
    )


async def test_an_event_stream_outlives_the_total_timeout_and_frees_its_slot(
    app, agent, monkeypatch
):
    monkeypatch.setattr(proxy, "TIMEOUT_S", 0.2)
    monkeypatch.setattr(proxy, "STREAM_READ_TIMEOUT_S", 0.5)
    release = asyncio.Event()
    agent.respond = _sse(Ticking(ticks=8, every=0.1, release=release))  # 0.8 s: 4x TIMEOUT_S
    call, sent, done = await _call(app, "/agents/echo/v1/tasks/t1/events")
    start = await asyncio.wait_for(sent.get(), 5)
    assert start["status"] == 200
    # Headers are in: the in-flight slot is back, a stream slot is taken.
    assert app.state.proxy_in_flight == {} and app.state.proxy_streams == {"echo": 1}
    release.set()
    body = await _body(sent)
    assert body.count(b": keep-alive") == 8 and b'"succeeded"' in body
    done.set()
    await asyncio.wait_for(call, 5)
    assert app.state.proxy_streams == {} and app.state.proxy_in_flight == {}


async def test_a_quiet_event_stream_is_cut_after_the_read_timeout(app, agent, monkeypatch):
    monkeypatch.setattr(proxy, "STREAM_READ_TIMEOUT_S", 0.2)
    agent.respond = _sse(Ticking(ticks=2, every=1.0))  # silent for 1 s after a keep-alive
    call, sent, done = await _call(app, "/agents/echo/v1/tasks/t1/events")
    assert (await asyncio.wait_for(sent.get(), 5))["status"] == 200
    body = await _body(sent)
    assert body == b": keep-alive\n\n"  # then cut: nothing came for longer than 0.2 s
    done.set()
    await asyncio.wait_for(call, 5)
    assert app.state.proxy_streams == {}


async def test_any_other_answer_has_the_total_timeout(app, agent, monkeypatch):
    monkeypatch.setattr(proxy, "TIMEOUT_S", 0.3)

    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(10):
                yield b"x"
                await asyncio.sleep(0.1)

    agent.respond = lambda r: httpx.Response(
        200, headers={"Content-Type": "application/json"}, stream=Trickle()
    )
    call, sent, done = await _call(app, "/agents/echo/v1/runs")
    assert (await asyncio.wait_for(sent.get(), 5))["status"] == 200
    assert len(await _body(sent)) < 10  # cut at 0.3 s in all
    done.set()
    await asyncio.wait_for(call, 5)
    assert app.state.proxy_in_flight == {}


async def test_an_agent_slow_to_answer_is_504(app, fake_target, agent, monkeypatch):
    monkeypatch.setattr(proxy, "TIMEOUT_S", 0.2)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2)
        return httpx.Response(200)

    app.state.proxy_http = proxy.make_client(httpx.MockTransport(slow))
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/v1/tasks/t1/events")
    assert r.status_code == 504 and r.json() == {"detail": "The agent didn't answer in time."}
    assert app.state.proxy_in_flight == {}


async def test_the_51st_stream_is_429(app, agent):
    assert proxy.MAX_STREAMS == 50
    app.state.proxy_streams["echo"] = proxy.MAX_STREAMS
    stream = Ticking(ticks=0, every=0)
    agent.respond = _sse(stream)
    async with public_client(app) as pub:
        r = await pub.get("/agents/echo/v1/tasks/t1/events")
        assert r.status_code == 429
        assert r.json() == {"detail": "This agent is busy — try again shortly."}
        assert stream.closed  # the agent's stream was closed, not left open
        # Other requests don't use the stream budget.
        agent.respond = lambda r: httpx.Response(200, json={"ok": True})
        assert (await pub.get("/agents/echo/v1/tasks")).status_code == 200
    assert app.state.proxy_in_flight == {}
    assert app.state.proxy_streams == {"echo": proxy.MAX_STREAMS}  # untouched


async def test_open_streams_never_take_in_flight_slots(app, agent, monkeypatch):
    monkeypatch.setattr(proxy, "MAX_IN_FLIGHT", 2)
    gates = []
    calls = []
    for _ in range(4):  # more streams than in-flight slots
        gate = asyncio.Event()
        gates.append(gate)
        agent.respond = _sse(Ticking(ticks=1, every=0, release=gate))
        call, sent, done = await _call(app, "/agents/echo/v1/tasks/t1/events")
        assert (await asyncio.wait_for(sent.get(), 5))["status"] == 200
        calls.append((call, sent, done))
    assert app.state.proxy_streams == {"echo": 4} and app.state.proxy_in_flight == {}
    for gate, (call, sent, done) in zip(gates, calls, strict=True):
        gate.set()
        await _body(sent)
        done.set()
        await asyncio.wait_for(call, 5)
    assert app.state.proxy_streams == {}


async def test_proxy_forwards_user_header(app, agent):
    async with public_client(app) as pub:
        r = await pub.post(
            "/agents/echo/v1/conversations",
            content=b"{}",
            headers={"Authorization": "Bearer k", "X-User-Id": "user-123"},
        )
    assert r.status_code == 200
    assert agent.seen[0].headers["x-user-id"] == "user-123"
