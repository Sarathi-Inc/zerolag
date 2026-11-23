"""The MCP endpoint (ADR 0015, #187): who may call it, which protocol, and its metadata.

The calls go through the SDK's own client, in-process, so what's tested is what an MCP
app would send.
"""

import ast
from pathlib import Path

import mcp_types as types
import pytest
import pytest_asyncio
from mcp.server.lowlevel.server import Server

from agent_gateway.mcp import PROTOCOL, caller

from .conftest import ISSUER, MCP_AUDIENCE, RESOURCE, bearer, mcp_client, serve_mcp


async def who(ctx, params):
    """A stand-in tool list that says who's calling: the adapter's identity, as seen by
    a handler."""
    me = caller()
    name = f"t_{me.tenant_id[-8:]}_{me.principal_id}"[:64]
    return types.ListToolsResult(tools=[types.Tool(name=name, input_schema={"type": "object"})])


@pytest_asyncio.fixture
async def mcp_gateway(gateway):
    """/mcp with a stand-in tool list that says who's calling."""
    async with serve_mcp(gateway, Server("agent-builder", on_list_tools=who)) as served:
        yield served


def rpc(method="tools/list", **params):
    """A request as a 2026-07-28 client sends it: its version and capabilities in _meta."""
    meta = {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"_meta": meta, **params}}


def headers(token=None, version=PROTOCOL, method="tools/list"):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if version:
        h["MCP-Protocol-Version"] = version
    if method:
        h["Mcp-Method"] = method
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


async def test_an_mcp_client_signs_in_with_a_token_for_this_endpoint(mcp_gateway):
    token = mcp_gateway["issuer"].token(aud=MCP_AUDIENCE)
    async with mcp_client(mcp_gateway["app"], token) as client:
        assert client.protocol_version == PROTOCOL
        tools = (await client.list_tools()).tools
    # The handler saw the caller the token names: acme's alice.
    assert [t.name for t in tools] == [f"t_{mcp_gateway['acme'][-8:]}_alice-subject"]


async def test_each_tenant_is_seen_as_itself(mcp_gateway):
    token = mcp_gateway["issuer"].token(aud=MCP_AUDIENCE, organization=["globex"], sub="bob")
    async with mcp_client(mcp_gateway["app"], token) as client:
        tools = (await client.list_tools()).tools
    assert [t.name for t in tools] == [f"t_{mcp_gateway['globex'][-8:]}_bob"]


async def test_a_token_for_rest_isnt_accepted_here_and_one_for_mcp_isnt_accepted_on_rest(
    mcp_gateway,
):
    http, issuer = mcp_gateway["client"], mcp_gateway["issuer"]
    rest_token = issuer.token()  # the builder UI's audience
    refused = await http.post("/mcp", json=rpc(), headers=headers(rest_token))
    assert refused.status_code == 401
    challenge = refused.headers["WWW-Authenticate"]
    assert challenge == (
        'Bearer resource_metadata="http://gw/.well-known/oauth-protected-resource/mcp", '
        'error="invalid_token"'
    )
    assert refused.json()["error"]["message"] == "the token isn't valid here"
    assert refused.json()["id"] == 1  # a refusal names the request it refuses (#192)
    mcp_token = issuer.token(aud=MCP_AUDIENCE)
    assert (await http.get("/v1/whoami", headers=bearer(mcp_token))).status_code == 401
    assert (await http.get("/v1/whoami", headers=bearer(rest_token))).status_code == 200


async def test_no_credential_says_where_to_sign_in(mcp_gateway):
    refused = await mcp_gateway["client"].post("/mcp", json=rpc(), headers=headers())
    assert refused.status_code == 401
    assert refused.headers["WWW-Authenticate"] == (
        'Bearer resource_metadata="http://gw/.well-known/oauth-protected-resource/mcp"'
    )


async def test_the_metadata_names_the_issuer(mcp_gateway):
    for path in (
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-protected-resource",
    ):
        found = await mcp_gateway["client"].get(path)
        assert found.status_code == 200, path
        assert found.json() == {
            "resource": RESOURCE,
            "authorization_servers": [ISSUER],
            "bearer_methods_supported": ["header"],
            "resource_name": "Agent Builder",
        }


async def test_an_api_key_works_too(mcp_gateway):
    http = mcp_gateway["client"]
    admin = bearer(mcp_gateway["issuer"].token())
    made = await http.post("/v1/api-keys", headers=admin, json={"name": "mcp", "roles": ["member"]})
    assert made.status_code == 201, made.text
    async with mcp_client(mcp_gateway["app"], made.json()["key"]) as client:
        tools = (await client.list_tools()).tools
    assert len(tools) == 1 and tools[0].name.startswith(f"t_{mcp_gateway['acme'][-8:]}_")


@pytest.mark.parametrize("version", [None, "2025-11-25", "2099-01-01"])
async def test_only_2026_07_28_is_served(mcp_gateway, version):
    token = mcp_gateway["issuer"].token(aud=MCP_AUDIENCE)
    refused = await mcp_gateway["client"].post(
        "/mcp", json=rpc(), headers=headers(token, version=version)
    )
    assert refused.status_code == 400
    error = refused.json()["error"]
    assert refused.json()["id"] == 1
    assert error["code"] == types.UNSUPPORTED_PROTOCOL_VERSION
    assert error["data"] == {"supported": [PROTOCOL], "requested": version or ""}


@pytest.mark.parametrize("method", ["GET", "DELETE"])
async def test_only_posts(mcp_gateway, method):
    token = mcp_gateway["issuer"].token(aud=MCP_AUDIENCE)
    refused = await mcp_gateway["client"].request(method, "/mcp", headers=headers(token))
    assert refused.status_code == 405 and refused.headers["Allow"] == "POST"
    assert refused.json()["error"]["message"] == "MCP requests are POSTs to this URL"


async def test_each_request_is_audited_and_rate_limited_as_rest_is(mcp_gateway):
    from platform_db.callers import CallerLimits

    app, http, db = mcp_gateway["app"], mcp_gateway["client"], mcp_gateway["db"]
    token = mcp_gateway["issuer"].token(aud=MCP_AUDIENCE)
    answered = await http.post("/mcp", json=rpc(), headers=headers(token))
    assert answered.status_code == 200, answered.text
    async with db.tenant(mcp_gateway["acme"]) as conn:
        row = await conn.fetchrow(
            "SELECT principal_id, method, path, status FROM audit_events"
            " WHERE path = '/mcp' ORDER BY at DESC LIMIT 1"
        )
    assert dict(row) == {"principal_id": "alice-subject", "method": "POST", "path": "/mcp",
                         "status": 200}  # fmt: skip
    limits = CallerLimits(db, requests_per_minute=6)  # a burst of one
    mcp_gateway["adapter"].callers = limits
    app.state.callers = limits
    first = await http.post("/mcp", json=rpc(), headers=headers(token))
    second = await http.post("/mcp", json=rpc(), headers=headers(token))
    assert first.status_code == 200 and second.status_code == 429
    assert second.json()["id"] == 1
    assert int(second.headers["Retry-After"]) >= 1
    # One bucket per caller, shared with REST: REST is over the limit now too.
    rest = await http.get("/v1/whoami", headers=bearer(mcp_gateway["issuer"].token()))
    assert rest.status_code == 429


@pytest.mark.parametrize("module", ["mcp", "mcp_tools", "mcp_calls", "mcp_runs"])
def test_the_adapter_holds_no_agent_logic(module):
    """It calls the gateway's registry and runs, never the engine or a worker. It may
    name the engine's errors, to answer them as REST does."""
    import importlib

    source = Path(importlib.import_module(f"agent_gateway.{module}").__file__).read_text()
    imported = {
        name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in (
            [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
        )
    }
    logic = {m for m in imported if m.split(".")[0] in {"agent_engine", "agent_worker"}}
    assert logic <= {"agent_engine.errors"}


async def test_a_refusal_names_its_request_when_it_can(mcp_gateway):
    """2026-07-28: an error answers with the request's id (#192, the conformance suite's
    sep-2575-http-server-error-jsonrpc-id). One that can't be read gets null."""
    http = mcp_gateway["client"]
    named = await http.post("/mcp", json={**rpc(), "id": "req-301"}, headers=headers())
    assert named.status_code == 401 and named.json()["id"] == "req-301"
    unreadable = await http.post("/mcp", content=b"{not json", headers=headers())
    assert unreadable.status_code == 401 and unreadable.json()["id"] is None


async def test_a_body_over_the_limit_is_refused_before_anyone_signs_in(mcp_gateway):
    from agent_gateway.mcp import MAX_BODY

    refused = await mcp_gateway["client"].post(
        "/mcp", content=b"x" * (MAX_BODY + 1), headers=headers()
    )
    assert refused.status_code == 413
    assert refused.json()["error"]["code"] == -32600


async def test_a_rebound_host_or_a_foreign_origin_is_refused_before_anything_else(mcp_gateway):
    """DNS rebinding (#192): a page that renamed itself to this address. MCP: servers
    MUST validate the Origin header."""
    http, token = mcp_gateway["client"], mcp_gateway["issuer"].token(aud=MCP_AUDIENCE)
    rebound = await http.post(
        "/mcp", json=rpc(), headers={**headers(token), "Host": "evil.example:8480"}
    )
    assert rebound.status_code == 421 and rebound.json()["id"] == 1
    foreign = await http.post(
        "/mcp", json=rpc(), headers={**headers(token), "Origin": "http://evil.example"}
    )
    assert foreign.status_code == 403
    own = await http.post("/mcp", json=rpc(), headers={**headers(token), "Origin": "http://gw"})
    assert own.status_code == 200  # the resource's own origin
    app = await http.post("/mcp", json=rpc(), headers=headers(token))
    assert app.status_code == 200  # an app, not a browser: no Origin at all


def test_loopback_serves_any_port_and_an_operator_adds_more():
    from agent_gateway.mcp import _matches, _rebinding_rules

    hosts, origins = _rebinding_rules("http://127.0.0.1:8480/mcp", (), ())
    for host in ("127.0.0.1:8480", "127.0.0.1:8499", "localhost:3000", "[::1]:8480"):
        assert _matches(host, hosts), host
    for host in ("evil.example:8480", "127.0.0.1.evil.example:80", "127.0.0.1:abc"):
        assert not _matches(host, hosts), host
    assert _matches("http://localhost:6274", origins)  # e.g. the MCP Inspector, locally
    assert not _matches("http://evil.example", origins)
    hosts, origins = _rebinding_rules(
        "https://agents.example.com/mcp", ("mcp.internal:*",), ("https://app.example.com",)
    )
    assert _matches("agents.example.com", hosts) and _matches("mcp.internal:9000", hosts)
    assert not _matches("127.0.0.1:8480", hosts)  # loopback only when served on loopback
    assert _matches("https://app.example.com", origins)
    assert not _matches("http://localhost:3000", origins)
