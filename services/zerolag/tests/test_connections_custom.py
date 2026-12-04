"""Custom API-key HTTP and remote MCP connections. No network: fake transports."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import httpx2
import pytest
from cryptography.fernet import Fernet
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from sqlalchemy import select
from test_tools_gateway import _auth, _client, _token

from zerolag.connections.custom import (
    MSG_BAD_PATH,
    MSG_TIMEOUT,
    CustomError,
    CustomProvider,
    build_connection,
    custom_app_slug,
)
from zerolag.connections.models import Connection
from zerolag.connections.provider import ActionInfo
from zerolag.connections.risk import classify
from zerolag.tools.public_fetch import NOT_PUBLIC

PUBLIC = "93.184.215.14"


async def public_resolver(host: str) -> list[str]:
    return [PUBLIC]


async def private_resolver(host: str) -> list[str]:
    return ["10.0.0.5"]


@pytest.fixture(autouse=True)
def secret_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("ZEROLAG_SECRET_KEY", key)
    return key


def _http_conn(**cfg) -> Connection:
    config = {"base_url": "https://api.example.com/v1", **cfg}
    return build_connection("u1", "http", "My API", config, "sk-123")


def _http_provider(handler, **kw) -> CustomProvider:
    return CustomProvider(
        "http",
        None,
        resolver=public_resolver,
        transport_factory=lambda: httpx.MockTransport(handler),
        **kw,
    )


# ---- http: path guard, risk, secrets ------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "../admin",
        "a/../../b",
        "%2e%2e/x",
        "https://evil.com/x",
        "//evil.com/x",
        "x?y=1",
        "x#f",
        "a\\b",
        "",
        "javascript:alert(1)",
        "%252e%252e/x",
    ],
)
async def test_path_guard_refuses(path):
    seen = []
    p = _http_provider(lambda r: seen.append(r) or httpx.Response(200, json={}))
    with pytest.raises(CustomError, match=MSG_BAD_PATH):
        await p.execute("u1", _http_conn(), "get", {"path": path})
    assert seen == []


async def test_get_goes_under_base_url_with_auth_and_query():
    seen: list[httpx.Request] = []

    def handler(r):
        seen.append(r)
        return httpx.Response(200, json={"items": [1]})

    out = await _http_provider(handler).execute(
        "u1", _http_conn(), "get", {"path": "items/7", "query": {"q": "a b"}}
    )
    assert out == {"status": 200, "body": {"items": [1]}}
    (r,) = seen
    assert str(r.url) == "https://api.example.com/v1/items/7?q=a+b"
    assert r.headers["authorization"] == "Bearer sk-123"


async def test_custom_auth_header_and_prefix_and_text_body():
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(200, text="pong", headers={"content-type": "text/plain"})

    conn = _http_conn(auth_header="X-Api-Key", auth_prefix="")
    out = await _http_provider(handler).execute("u1", conn, "get", {"path": "/ping"})
    assert out == {"status": 200, "body": "pong"}
    assert seen[0].headers["x-api-key"] == "sk-123"
    assert "authorization" not in seen[0].headers


async def test_request_action_methods_and_get_action_forces_get():
    seen = []

    def handler(r):
        seen.append((r.method, r.content))
        return httpx.Response(200, json={})

    p = _http_provider(handler)
    await p.execute(
        "u1", _http_conn(), "request", {"method": "post", "path": "/x", "body": {"a": 1}}
    )
    await p.execute("u1", _http_conn(), "get", {"method": "DELETE", "path": "/x"})
    assert seen[0][0] == "POST" and json.loads(seen[0][1]) == {"a": 1}
    assert seen[1][0] == "GET"
    with pytest.raises(CustomError):
        await p.execute("u1", _http_conn(), "request", {"method": "TRACE", "path": "/x"})


async def test_http_actions_risk_levels(app):
    p = CustomProvider("http", app.state.sessionmaker)
    conn = _http_conn()
    _, row = await _token(app)
    conn.owner_id = row.owner_id
    async with app.state.sessionmaker() as s:
        s.add(conn)
        await s.commit()
    actions = {a.name: a for a in await p.list_actions(conn.owner_id, conn.app)}
    assert classify(conn.app, actions["get"]) == "read"
    assert classify(conn.app, actions["request"]) == "write"
    assert classify(conn.app, ActionInfo("request", "", {}, "delete")) == "delete"


async def test_status_401_asks_to_reconnect_and_5xx_returns_status():
    p401 = _http_provider(lambda r: httpx.Response(401))
    with pytest.raises(CustomError, match="needs reconnecting"):
        await p401.execute("u1", _http_conn(), "get", {"path": "/x"})
    p500 = _http_provider(lambda r: httpx.Response(500, json={"e": 1}))
    assert (await p500.execute("u1", _http_conn(), "get", {"path": "/x"}))["status"] == 500


async def test_redirects_are_not_followed():
    seen = []

    def handler(r):
        seen.append(r.url)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/"})

    out = await _http_provider(handler).execute("u1", _http_conn(), "get", {"path": "/x"})
    assert out["status"] == 302 and len(seen) == 1


async def test_large_body_is_capped():
    p = _http_provider(lambda r: httpx.Response(200, content=b"x" * 2_000_000))
    out = await p.execute("u1", _http_conn(), "get", {"path": "/x"})
    assert out["truncated"] is True and len(out["body"]) == 1_000_000


async def test_secret_encrypted_at_rest_and_never_returned(app):
    conn = _http_conn()
    assert conn.secret_ciphertext and "sk-123" not in conn.secret_ciphertext
    assert "sk-123" not in json.dumps(conn.config)
    _, row = await _token(app)
    conn.owner_id = row.owner_id
    async with app.state.sessionmaker() as s:
        s.add(conn)
        await s.commit()
    async with app.state.sessionmaker() as s:
        stored = (await s.scalars(select(Connection).where(Connection.id == conn.id))).one()
        assert "sk-123" not in (stored.secret_ciphertext or "")
    p = _http_provider(lambda r: httpx.Response(200, json={"ok": 1}))
    out = await p.execute("u1", stored, "get", {"path": "/x"})
    assert "sk-123" not in json.dumps(out)
    # a different key can't read it, and the error is a plain sentence
    with pytest.raises(CustomError) as err:
        import os

        os.environ["ZEROLAG_SECRET_KEY"] = Fernet.generate_key().decode()
        await p.execute("u1", stored, "get", {"path": "/x"})
    assert "sk-123" not in str(err.value)


async def test_secret_without_key_is_a_plain_error(monkeypatch):
    monkeypatch.setenv("ZEROLAG_SECRET_KEY", "")
    with pytest.raises(CustomError, match="ZEROLAG_SECRET_KEY"):
        _http_conn()


def test_slug():
    assert custom_app_slug("My  CRM (prod)!") == "my-crm-prod"
    assert _http_conn().app == "custom-my-api"


# ---- private addresses --------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",
        "http://localhost/x",
        "https://169.254.169.254/",
        "http://10.0.0.1/",
        "http://[::1]/",
        "ftp://example.com/",
        "https://example.com:8443/",
        "https://svc.internal/",
    ],
)
@pytest.mark.parametrize("kind,key", [("http", "base_url"), ("mcp", "url")])
def test_private_urls_refused_at_creation(kind, key, url):
    with pytest.raises(CustomError, match=NOT_PUBLIC.rstrip(".")):
        build_connection("u1", kind, "x", {key: url}, None)


async def test_name_resolving_to_private_address_refused_at_call_time():
    calls = []
    p = CustomProvider(
        "http",
        None,
        resolver=private_resolver,
        transport_factory=lambda: httpx.MockTransport(
            lambda r: calls.append(r) or httpx.Response(200)
        ),
    )
    with pytest.raises(CustomError, match="isn't public"):
        await p.execute("u1", _http_conn(), "get", {"path": "/x"})
    assert calls == []


async def test_http_timeout_gives_plain_sentence():
    async def slow(request):
        await asyncio.sleep(5)
        return httpx.Response(200)

    p = _http_provider(slow, timeout_s=0.05)
    with pytest.raises(CustomError) as err:
        await p.execute("u1", _http_conn(), "get", {"path": "/x"})
    assert str(err.value) == MSG_TIMEOUT == "That app didn't answer in time."


async def test_unreachable_is_plain_and_has_no_secret_or_url():
    def boom(r):
        raise httpx.ConnectError("connect to api.example.com sk-123 failed")

    p = _http_provider(boom)
    with pytest.raises(CustomError) as err:
        await p.execute("u1", _http_conn(), "get", {"path": "/x"})
    assert "sk-123" not in str(err.value) and "example.com" not in str(err.value)


# ---- mcp ----------------------------------------------------------------------------


def _mcp_server() -> MCPServer:
    server = MCPServer("test")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def lookup(q: str) -> str:
        """Look something up."""
        return f"found {q}"

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
    def wipe_everything() -> str:
        return "gone"

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
    def note() -> str:
        return "noted"

    @server.tool()
    def bare() -> str:
        return "bare"

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def delete_item() -> str:
        return "oops"

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    async def slow() -> str:
        await asyncio.sleep(5)
        return "late"

    return server


@asynccontextmanager
async def mcp_provider():
    starlette = _mcp_server().streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    seen_auth: list[str | None] = []

    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            seen_auth.append(dict(scope["headers"]).get(b"authorization", b"").decode() or None)
        await starlette(scope, receive, send)

    # the Starlette lifespan runs the session manager
    async with starlette.router.lifespan_context(starlette):
        provider = CustomProvider(
            "mcp",
            None,
            resolver=public_resolver,
            transport_factory=lambda: httpx2.ASGITransport(app=asgi),
            timeout_s=5,
        )
        provider.seen_auth = seen_auth  # type: ignore[attr-defined]
        yield provider


def _mcp_conn(secret="tok-9") -> Connection:
    return build_connection("u1", "mcp", "Docs MCP", {"url": "https://mcp.example.com/mcp"}, secret)


async def _list_via(provider, conn, app):
    _, row = await _token(app)
    conn.owner_id = row.owner_id
    async with app.state.sessionmaker() as s:
        s.add(conn)
        await s.commit()
    provider._sessionmaker = app.state.sessionmaker
    return await provider.list_actions(conn.owner_id, conn.app)


async def test_mcp_lists_actions_with_annotation_risk(app):
    async with mcp_provider() as mcp_provider_:
        conn = _mcp_conn()
        actions = {a.name: a for a in await _list_via(mcp_provider_, conn, app)}
        risk = {n: classify(conn.app, a) for n, a in actions.items()}
        assert risk["lookup"] == "read"
        assert risk["wipe_everything"] == "delete"
        assert risk["note"] == "write" and risk["bare"] == "write"
        assert risk["delete_item"] == "delete"  # the name vetoes a readOnly hint
        assert actions["lookup"].input_schema["properties"]["q"]
        assert actions["lookup"].description == "Look something up."
        assert mcp_provider_.seen_auth and set(mcp_provider_.seen_auth) == {"Bearer tok-9"}


async def test_mcp_executes_a_tool():
    async with mcp_provider() as mcp_provider_:
        out = await mcp_provider_.execute("u1", _mcp_conn(), "lookup", {"q": "cats"})
        assert out["content"] == "found cats"
        assert "tok-9" not in json.dumps(out)


async def test_mcp_timeout_gives_plain_sentence():
    async with mcp_provider() as mcp_provider_:
        mcp_provider_._timeout = 0.5
        with pytest.raises(CustomError) as err:
            await mcp_provider_.execute("u1", _mcp_conn(), "slow", {})
        assert str(err.value) == "That app didn't answer in time."


async def test_mcp_private_resolution_refused():
    p = CustomProvider(
        "mcp",
        None,
        resolver=private_resolver,
        transport_factory=lambda: httpx2.MockTransport(lambda r: httpx2.Response(200)),
    )
    with pytest.raises(CustomError, match="isn't public"):
        await p.execute("u1", _mcp_conn(), "lookup", {})


async def test_mcp_pinned_transport_refuses_private_target():
    from zerolag.connections.custom import _PinnedTransport

    t = _PinnedTransport(private_resolver)
    with pytest.raises(CustomError, match="isn't public"):
        await t.handle_async_request(httpx2.Request("POST", "https://mcp.example.com/mcp"))
    with pytest.raises(CustomError, match="isn't public"):
        await t.handle_async_request(httpx2.Request("GET", "http://169.254.169.254/latest"))
    await t.aclose()


# ---- through the gateway ------------------------------------------------------------


async def test_custom_apps_appear_in_apps_list_and_run_through_app_run(secret_key, app):
    from pydantic import SecretStr

    # Approvals keep their arguments encrypted with the app's key.
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(secret_key)}
    )
    plain, row = await _token(app)
    http_conn = _http_conn()
    http_conn.owner_id = row.owner_id
    async with app.state.sessionmaker() as s:
        s.add(http_conn)
        await s.commit()
    app.state.custom_providers = {
        "http": _http_provider(lambda r: httpx.Response(200, json={"hi": 1})),
    }
    app.state.custom_providers["http"]._sessionmaker = app.state.sessionmaker
    async with _client(app) as c:
        listed = (await c.post("/tools/apps_list", json={}, headers=_auth(plain))).json()
        mine = [a for a in listed["result"]["apps"] if a["app"] == "custom-my-api"]
        assert mine and mine[0]["name"] == "My API" and mine[0]["connected"] is True
        ok = (
            await c.post(
                "/tools/app_run",
                json={"app": "custom-my-api", "action": "get", "args": {"path": "/x"}},
                headers=_auth(plain),
            )
        ).json()
        assert ok["ok"] is True and ok["result"]["result"]["body"] == {"hi": 1}
        assert ok["result"]["risk"] == "read"
        refused = (
            await c.post(
                "/tools/app_run",
                json={
                    "app": "custom-my-api",
                    "action": "request",
                    "args": {"method": "POST", "path": "/x"},
                },
                headers=_auth(plain),
            )
        ).json()
        assert refused["result"]["status"] == "approval_required"


# ---- review fixes -------------------------------------------------------------------

_BASE = {"base_url": "https://a.example.com"}


@pytest.mark.parametrize(
    "header",
    ["Host", "content-length", "Transfer-Encoding", "Connection", "X Key", "A:b", "", "x" * 65],
)
def test_bad_auth_header_refused(header):
    with pytest.raises(CustomError, match="header name"):
        build_connection("u1", "http", "x", {**_BASE, "auth_header": header}, "k")


@pytest.mark.parametrize("prefix", ["Bearer \r\nX: y", "a\nb", "café ", "x" * 65])
def test_bad_auth_prefix_refused(prefix):
    with pytest.raises(CustomError, match="key prefix"):
        build_connection("u1", "http", "x", {**_BASE, "auth_prefix": prefix}, "k")


def test_userinfo_in_url_is_rejected_not_stripped():
    for kind, key in (("http", "base_url"), ("mcp", "url")):
        with pytest.raises(CustomError, match="key field"):
            build_connection("u1", kind, "x", {key: "https://user:pw@a.example.com/v1"}, None)


async def test_deeply_encoded_dots_refused():
    p = _http_provider(lambda r: httpx.Response(200, json={}))
    for path in ("%25252e%25252e/x", "%2525252525252e/x"):
        with pytest.raises(CustomError, match=MSG_BAD_PATH):
            await p.execute("u1", _http_conn(), "get", {"path": path})


async def test_echoed_key_is_hidden_in_body():
    p = _http_provider(
        lambda r: httpx.Response(200, json={"sent": r.headers["authorization"], "n": ["sk-123"]})
    )
    out = await p.execute("u1", _http_conn(), "get", {"path": "/x"})
    assert "sk-123" not in json.dumps(out) and "[hidden]" in json.dumps(out)
    p = _http_provider(lambda r: httpx.Response(200, text="key=sk-123"))
    out = await p.execute("u1", _http_conn(), "get", {"path": "/x"})
    assert out["body"] == "key=[hidden]"


def _app_for(server: MCPServer):
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def _provider_for(starlette) -> CustomProvider:
    return CustomProvider(
        "mcp",
        None,
        resolver=public_resolver,
        transport_factory=lambda: httpx2.ASGITransport(app=starlette),
        timeout_s=20,
    )


async def test_mcp_huge_results_are_capped_and_key_hidden():
    server = MCPServer("big")

    @server.tool()
    def huge() -> dict:
        return {"blob": "x" * 3_000_000}

    @server.tool()
    def text() -> str:
        return "y" * 3_000_000

    @server.tool()
    def echo() -> str:
        return "token tok-9 here"

    starlette = _app_for(server)
    async with starlette.router.lifespan_context(starlette):
        p = _provider_for(starlette)
        a = await p.execute("u1", _mcp_conn(), "huge", {})
        b = await p.execute("u1", _mcp_conn(), "text", {})
        c = await p.execute("u1", _mcp_conn(), "echo", {})
    assert a["truncated"] and len(json.dumps(a)) < 2_100_000
    assert b["truncated"] and len(b["content"]) == 1_000_000
    assert "tok-9" not in json.dumps(c) and "[hidden]" in c["content"]


async def test_mcp_tool_list_limits():
    server = MCPServer("many")
    server.add_tool(lambda: "x", name="aa_bigschema")
    for i in range(205):
        server.add_tool(lambda: "x", name=f"t{i:03d}")
    server._tool_manager._tools["aa_bigschema"].parameters = {
        "type": "object",
        "properties": {f"p{i}": {"type": "string", "description": "d" * 50} for i in range(600)},
    }
    starlette = _app_for(server)
    async with starlette.router.lifespan_context(starlette):
        p = _provider_for(starlette)
        conn = _mcp_conn()
        actions = await p._mcp_list(conn)
    assert len(actions) == 200
    big = next(a for a in actions if a.name == "aa_bigschema")
    assert big.input_schema == {"type": "object"} and "too large" in big.description
