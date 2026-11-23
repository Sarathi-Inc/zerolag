"""The MCP endpoint (ADR 0015, #187): who may call it, which protocol, and its metadata.

The calls go through the SDK's own client, in-process, so what's tested is what an MCP
app would send.
"""

import ast
import asyncio
from pathlib import Path

import httpx
import httpx2
import mcp_types as types
import pytest
import pytest_asyncio
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel.server import Server

from agent_gateway import mcp as adapter_module
from agent_gateway.app import create_app
from agent_gateway.identity import Authenticator, OidcVerifier
from agent_gateway.mcp import PROTOCOL, McpAdapter, caller

from .conftest import ISSUER, bearer

MCP_AUDIENCE = "agent-builder-mcp"
RESOURCE = "http://gw/mcp"


async def who(ctx, params):
    """A stand-in tool list that says who's calling: the adapter's identity, as seen by
    a handler."""
    me = caller()
    name = f"t_{me.tenant_id[-8:]}_{me.principal_id}"[:64]
    return types.ListToolsResult(tools=[types.Tool(name=name, input_schema={"type": "object"})])


@pytest_asyncio.fixture
async def mcp_gateway(gateway):
    """The gateway's app again, with /mcp: tokens for it need the MCP audience."""
    db, issuer = gateway["db"], gateway["issuer"]
    adapter = McpAdapter(
        Authenticator(db, OidcVerifier(ISSUER, MCP_AUDIENCE, jwks_url=issuer.jwks_url)),
        resource_url=RESOURCE,
        authorization_servers=(ISSUER,),
        server=Server("agent-builder", on_list_tools=who),
    )
    rest = gateway["app"].state.authenticator
    app = create_app(rest, db, registry=gateway["app"].state.registry, mcp=adapter)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    # The SDK's task group must start and end in one task; pytest's setup and teardown
    # are two. So it runs in a task of its own, as uvicorn's lifespan does.
    started, stop = asyncio.Event(), asyncio.Event()

    async def serve():
        async with adapter.run():
            started.set()
            await stop.wait()

    task = asyncio.create_task(serve())
    await started.wait()
    yield {**gateway, "app": app, "client": http, "adapter": adapter}
    stop.set()
    await task
    await http.aclose()


def mcp_client(app, token):
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://gw",
        headers={"Authorization": f"Bearer {token}"},
    )
    return Client(streamable_http_client(f"{RESOURCE}", http_client=http), mode=PROTOCOL)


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
    assert int(second.headers["Retry-After"]) >= 1
    # One bucket per caller, shared with REST: REST is over the limit now too.
    rest = await http.get("/v1/whoami", headers=bearer(mcp_gateway["issuer"].token()))
    assert rest.status_code == 429


def test_the_adapter_holds_no_agent_logic():
    """It calls the gateway's registry and runs, never the engine or a worker."""
    tree = ast.parse(Path(adapter_module.__file__).read_text())
    imported = {
        name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in (
            [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
        )
    }
    assert not {m for m in imported if m.split(".")[0] in {"agent_engine", "agent_worker"}}
