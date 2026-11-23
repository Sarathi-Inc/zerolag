"""MCP discovery (ADR 0015 §3, #188): what an MCP app sees in tools/list.

Each agent the caller may run is a tool, described by its published spec; then the run
tools. Nothing of another tenant's, nothing beyond a key's agents.
"""

import copy

import pytest
import pytest_asyncio

from agent_gateway.mcp_tools import (
    CANCEL_RUN,
    GET_RESULT,
    GET_RUN,
    LIST_RUNS,
    agent_tool,
    result_schema,
)

from .conftest import MCP_AUDIENCE, mcp_client, serve_mcp
from .test_registry import as_role, example, publish

RUN_TOOL_NAMES = [GET_RUN, GET_RESULT, CANCEL_RUN, LIST_RUNS]


@pytest_asyncio.fixture
async def mcp_gateway(gateway):
    async with serve_mcp(gateway) as served:
        yield served


def token(gw, *roles, **claims):
    return gw["issuer"].token(
        aud=MCP_AUDIENCE, realm_access={"roles": list(roles or ("member",))}, **claims
    )


async def listed(gw, credential):
    async with mcp_client(gw["app"], credential) as client:
        return (await client.list_tools()).tools


async def test_each_runnable_agent_is_a_tool_in_id_order_then_the_run_tools(mcp_gateway):
    for name in ("support-triage.yaml", "reply-approval.yaml", "notes-search.yaml"):
        assert (await publish(mcp_gateway, example(name))).status_code == 201
    tools = await listed(mcp_gateway, token(mcp_gateway))
    assert [t.name for t in tools] == ["notes-search", "reply-approval", "support-triage",
                                       *RUN_TOOL_NAMES]  # fmt: skip


async def test_a_tool_is_described_by_its_spec(mcp_gateway):
    spec = example("reply-approval.yaml")
    assert (await publish(mcp_gateway, spec)).status_code == 201
    tool = (await listed(mcp_gateway, token(mcp_gateway)))[0]
    assert tool.name == "reply-approval" and tool.title == spec["metadata"]["name"]
    assert tool.input_schema == spec["contract"]["input"]
    # Every answer is the run envelope; the agent's own result is its `output`.
    assert tool.output_schema == result_schema(spec["contract"]["output"])
    assert tool.output_schema["properties"]["output"] == spec["contract"]["output"]
    assert tool.annotations.read_only_hint is False and tool.annotations.destructive_hint is True
    assert tool.annotations.idempotent_hint is False
    assert "A person with the support_lead role approves in the approvals inbox" in tool.description
    assert "It changes things outside itself." in tool.description
    assert spec["metadata"]["description"].strip() in tool.description


async def test_a_read_only_agent_says_so(mcp_gateway):
    assert (await publish(mcp_gateway, example("notes-search.yaml"))).status_code == 201
    tool = (await listed(mcp_gateway, token(mcp_gateway)))[0]
    assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False
    assert tool.annotations.open_world_hint is True  # it reads a connector
    assert "It only reads and answers." in tool.description
    assert "approves" not in tool.description


async def test_the_tool_is_the_version_a_new_run_gets(mcp_gateway):
    first = example("support-triage.yaml")
    second = copy.deepcopy(first) | {"version": "1.1.0"}
    second["metadata"] = {**first["metadata"], "name": "Support triage, the new one"}
    for spec in (first, second):
        assert (await publish(mcp_gateway, spec)).status_code == 201
    member = token(mcp_gateway)
    assert (await listed(mcp_gateway, member))[0].title == "Support triage, the new one"
    # Released: the stable version, whatever's newer.
    pinned = await mcp_gateway["client"].put(
        "/v1/agents/support-triage/release",
        headers=as_role(mcp_gateway, "owner"),
        json={"stable_version": "1.0.0"},
    )
    assert pinned.status_code == 200, pinned.text
    assert (await listed(mcp_gateway, member))[0].title == first["metadata"]["name"]


async def test_a_retired_agent_isnt_offered(mcp_gateway):
    assert (await publish(mcp_gateway, example("notes-search.yaml"))).status_code == 201
    async with mcp_gateway["db"].tenant(mcp_gateway["acme"]) as conn:
        await conn.execute("UPDATE agents SET status = 'retired'")
    assert [t.name for t in await listed(mcp_gateway, token(mcp_gateway))] == RUN_TOOL_NAMES


async def test_another_tenants_agents_are_never_listed(mcp_gateway):
    assert (await publish(mcp_gateway, example("support-triage.yaml"))).status_code == 201
    globex = token(mcp_gateway, organization=["globex"], sub="bob")
    assert [t.name for t in await listed(mcp_gateway, globex)] == RUN_TOOL_NAMES


async def test_a_key_limited_to_some_agents_lists_only_those(mcp_gateway):
    for name in ("support-triage.yaml", "notes-search.yaml"):
        assert (await publish(mcp_gateway, example(name))).status_code == 201
    made = await mcp_gateway["client"].post(
        "/v1/api-keys",
        headers=as_role(mcp_gateway, "admin", "member"),
        json={"name": "triage-bot", "roles": ["member"], "agents": ["support-triage"]},
    )
    tools = await listed(mcp_gateway, made.json()["key"])
    assert [t.name for t in tools] == ["support-triage", *RUN_TOOL_NAMES]


async def test_a_caller_who_may_not_run_agents_sees_nothing(mcp_gateway):
    assert (await publish(mcp_gateway, example("notes-search.yaml"))).status_code == 201
    assert await listed(mcp_gateway, token(mcp_gateway, "offline_access")) == []


async def test_the_list_says_how_long_it_stays_fresh_and_for_whom(mcp_gateway):
    from .test_mcp import headers, rpc

    answered = await mcp_gateway["client"].post(
        "/mcp", json=rpc(), headers=headers(token(mcp_gateway))
    )
    result = answered.json()["result"]
    assert (result["ttlMs"], result["cacheScope"]) == (60_000, "private")


def test_an_output_that_isnt_an_object_still_sits_in_the_envelope():
    spec = example("notes-search.yaml")
    spec["contract"]["output"] = {"type": "string"}
    schema = agent_tool("notes-search", spec).output_schema
    assert schema["type"] == "object" and schema["properties"]["output"] == {"type": "string"}


@pytest.mark.parametrize("name", [GET_RUN, GET_RESULT, CANCEL_RUN, LIST_RUNS])
def test_no_agent_can_take_a_run_tools_name(name):
    import re

    from agent_spec.spec import AGENT_ID_PATTERN

    assert not re.match(AGENT_ID_PATTERN, name)
