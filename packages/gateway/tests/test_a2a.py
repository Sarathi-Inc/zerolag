"""The A2A endpoint (ADR 0016, #205): cards, who may see them, and the platform card."""

import ast
import importlib
from pathlib import Path

import pytest
import pytest_asyncio

from .conftest import A2A_AUDIENCE, ISSUER, MCP_AUDIENCE, bearer, serve_a2a
from .test_registry import as_role, example, publish

V1 = {"A2A-Version": "1.0"}


@pytest_asyncio.fixture
async def a2a(gateway):
    served = serve_a2a(gateway)
    yield served
    await served["client"].aclose()


def token(gw, *roles, **claims):
    return gw["issuer"].token(
        aud=A2A_AUDIENCE, realm_access={"roles": list(roles or ("member",))}, **claims
    )


async def card(gw, agent_id, credential=None):
    headers = bearer(credential) if credential else {}
    return await gw["client"].get(f"/a2a/agents/{agent_id}/.well-known/agent-card.json",
                                  headers=headers)  # fmt: skip


def rpc(method, params=None, id=1):
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}


async def test_an_agents_card_is_its_published_spec(a2a):
    spec = example("reply-approval.yaml")
    assert (await publish(a2a, spec)).status_code == 201
    found = await card(a2a, "reply-approval", token(a2a))
    assert found.status_code == 200, found.text
    body = found.json()
    assert body["name"] == spec["metadata"]["name"] and body["version"] == spec["version"]
    [interface] = body["supportedInterfaces"]
    assert interface == {"url": "http://gw/a2a/agents/reply-approval",
                         "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}  # fmt: skip
    [skill] = body["skills"]
    assert skill["id"] == "reply-approval"
    assert "A person with the support_lead role approves" in skill["description"]
    assert "It changes things outside itself." in skill["description"]
    assert body["capabilities"]["streaming"] is True
    assert body["capabilities"].get("pushNotifications", False) is False
    [extension] = body["capabilities"]["extensions"]
    assert extension["uri"] == "io.sarathi/input-schema"
    assert extension["params"]["schema"] == spec["contract"]["input"]
    assert set(body["securitySchemes"]) == {"bearer", "oidc"}
    assert body["securitySchemes"]["oidc"]["openIdConnectSecurityScheme"]["openIdConnectUrl"] == (
        f"{ISSUER}/.well-known/openid-configuration"
    )
    assert found.headers["ETag"] and "private" in found.headers["Cache-Control"]
    from datetime import datetime
    from email.utils import parsedate_to_datetime

    agent = await a2a["client"].get("/v1/agents/reply-approval", headers=as_role(a2a, "member"))
    published = datetime.fromisoformat(agent.json()["published_at"])
    modified = parsedate_to_datetime(found.headers["Last-Modified"])
    assert abs((modified - published).total_seconds()) < 1  # when this version was published


async def test_the_sdk_reads_the_card(a2a):
    """The official client parses it: a card A2A clients can use."""
    import httpx
    from a2a.client.card_resolver import A2ACardResolver

    assert (await publish(a2a, example("support-triage.yaml"))).status_code == 201
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=a2a["app"]), headers=bearer(token(a2a))
    )
    resolved = await A2ACardResolver(http, "http://gw/a2a/agents/support-triage").get_agent_card()
    assert resolved.name and resolved.skills[0].id == "support-triage"
    assert resolved.supported_interfaces[0].url == "http://gw/a2a/agents/support-triage"
    await http.aclose()


async def test_plain_text_is_offered_when_the_input_is_one_string(a2a):
    from agent_gateway.a2a import text_field

    spec = example("support-triage.yaml")  # message and customer_email: not one string
    assert text_field(spec["contract"]["input"]) is None
    one = {"type": "object", "required": ["feedback"],
           "properties": {"feedback": {"type": "string"}}}  # fmt: skip
    assert text_field(one) == "feedback"
    assert text_field({**one, "properties": {"feedback": {"type": "integer"}}}) is None
    card_ = a2a["adapter"].agent_card("fb", {"metadata": {"name": "Fb"}, "version": "1.0.0",
                                             "contract": {"input": one}})  # fmt: skip
    assert list(card_.default_input_modes) == ["application/json", "text/plain"]


async def test_a_card_needs_a_credential_for_this_endpoint(a2a):
    assert (await publish(a2a, example("support-triage.yaml"))).status_code == 201
    none = await card(a2a, "support-triage")
    assert none.status_code == 401 and none.headers["WWW-Authenticate"].startswith("Bearer")
    for wrong in (a2a["issuer"].token(), a2a["issuer"].token(aud=MCP_AUDIENCE)):
        refused = await card(a2a, "support-triage", wrong)  # REST's and MCP's tokens
        assert (
            refused.status_code == 401
            and 'error="invalid_token"' in refused.headers["WWW-Authenticate"]
        )
    a2a_token = token(a2a)
    assert (await a2a["client"].get("/v1/whoami", headers=bearer(a2a_token))).status_code == 401


async def test_nobody_else_learns_an_agent_exists(a2a):
    for name in ("support-triage.yaml", "notes-search.yaml"):
        assert (await publish(a2a, example(name))).status_code == 201
    globex = token(a2a, organization=["globex"], sub="bob")
    assert (await card(a2a, "support-triage", globex)).status_code == 404  # another tenant
    assert (await card(a2a, "no-such-agent", token(a2a))).status_code == 404
    made = await a2a["client"].post(
        "/v1/api-keys",
        headers=as_role(a2a, "admin", "member"),
        json={"name": "triage-bot", "roles": ["member"], "agents": ["support-triage"]},
    )
    key = made.json()["key"]
    assert (await card(a2a, "support-triage", key)).status_code == 200  # API keys work
    assert (await card(a2a, "notes-search", key)).status_code == 404  # not this key's
    assert (await card(a2a, "support-triage", token(a2a, "offline_access"))).status_code == 404


async def test_the_platform_card_is_public_and_names_no_agent(a2a):
    assert (await publish(a2a, example("support-triage.yaml"))).status_code == 201
    found = await a2a["client"].get("/.well-known/agent-card.json")
    assert found.status_code == 200
    body = found.json()
    assert [k["id"] for k in body["skills"]] == ["find-agents"]  # a card needs one
    assert "support-triage" not in found.text
    assert "/a2a/agents/{agent_id}" in body["description"]
    assert body["supportedInterfaces"][0]["url"] == "http://gw/a2a"


async def test_the_platform_endpoint_runs_nothing(a2a):
    answered = await a2a["client"].post(
        "/a2a", json=rpc("GetTask", {"id": "x"}), headers={**bearer(token(a2a)), **V1}
    )
    error = answered.json()["error"]
    assert error["code"] == -32004 and "/a2a/agents/{agent_id}" in error["message"]


@pytest.mark.parametrize("version", [None, "0.3", "2.0"])
async def test_only_a2a_1_0_is_served(a2a, version):
    assert (await publish(a2a, example("support-triage.yaml"))).status_code == 201
    headers = bearer(token(a2a)) | ({"A2A-Version": version} if version else {})
    answered = await a2a["client"].post(
        "/a2a/agents/support-triage", json=rpc("GetTask", {"id": "x"}), headers=headers
    )
    assert answered.json()["error"]["code"] == -32009  # VersionNotSupported


async def test_each_request_is_audited_and_rate_limited_as_rest_is(a2a):
    from platform_db.callers import CallerLimits

    assert (await publish(a2a, example("support-triage.yaml"))).status_code == 201
    a2a_token = token(a2a)
    assert (await card(a2a, "support-triage", a2a_token)).status_code == 200
    async with a2a["db"].tenant(a2a["acme"]) as conn:
        row = await conn.fetchrow(
            "SELECT path, status FROM audit_events WHERE path LIKE '/a2a/%' ORDER BY at DESC"
        )
    assert dict(row) == {"path": "/a2a/agents/support-triage/.well-known/agent-card.json",
                         "status": 200}  # fmt: skip
    limits = CallerLimits(a2a["db"], requests_per_minute=6)  # a burst of one
    a2a["adapter"].callers = limits
    a2a["app"].state.callers = limits
    first = await card(a2a, "support-triage", a2a_token)
    second = await card(a2a, "support-triage", a2a_token)
    assert first.status_code == 200 and second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1


@pytest.mark.parametrize("module", ["a2a", "a2a_tasks"])
def test_the_adapter_holds_no_agent_logic(module):
    """It may name the engine's errors, to answer them as REST does; nothing else."""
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
