"""MCP at /mcp and A2A at /a2a (with the public agent card), ported from
templates/{chat,io}/tests/test_mcp_a2a.py, plus the MCP and A2A parts of their
test_hardening.py, test_users.py and test_tools_loop.py (left out of the earlier ports)."""

import dataclasses
import json

import pytest

from agents.fakes import TOOLS, a2a_message, tool_use, wants

UNEXPECTED = "Something went wrong running the agent."
TOO_LONG = "The input is too long (max 100,000 characters)."
EMPTY = "The input is empty."

both = pytest.mark.parametrize("template_name", ["chat", "io"])
io = pytest.mark.parametrize("template_name", ["io"])


def user(agent, name):
    return {**agent.auth, "X-User-Id": name}


# ---- chat ----


async def test_mcp_send_message_keeps_the_conversation(make_native_agent):
    async with make_native_agent(replies=["Order number?", "Thanks."]) as agent:
        async with agent.mcp() as mcp:
            tools = (await mcp.list_tools()).tools
            first = await mcp.call_tool("send_message", {"message": "Refund please"})
            cid = first.structured_content["conversation_id"]
            second = await mcp.call_tool(
                "send_message", {"message": "It's 123", "conversation_id": cid}
            )
        recorded = await agent.runs()
    assert [t.name for t in tools] == ["send_message"]
    assert tools[0].input_schema["required"] == ["message"]
    assert not first.is_error
    assert first.structured_content["reply"] == "Order number?"
    assert cid.startswith("conv_")
    assert second.structured_content == {"conversation_id": cid, "reply": "Thanks."}
    assert agent.model.requests[1]["body"]["messages"] == [
        {"role": "user", "content": "Refund please"},
        {"role": "assistant", "content": "Order number?"},
        {"role": "user", "content": "It's 123"},
    ]
    assert [r["conversation_id"] for r in recorded] == [cid, cid]


async def test_mcp_unknown_conversation_is_a_tool_error(make_native_agent):
    async with make_native_agent() as agent, agent.mcp() as mcp:
        result = await mcp.call_tool(
            "send_message", {"message": "hi", "conversation_id": "conv_nope"}
        )
    assert result.is_error
    assert "conversation" in result.content[0].text.lower()
    assert agent.model.requests == []


async def test_a2a_context_is_a_conversation(make_native_agent):
    async with make_native_agent(replies=["Order number?", "Thanks."]) as agent:
        first = await agent.client.post(
            "/a2a", json=a2a_message("Refund please", "ctx-1"), headers=agent.auth
        )
        second = await agent.client.post(
            "/a2a", json=a2a_message("It's 123", "ctx-1"), headers=agent.auth
        )
        recorded = await agent.runs()
    assert first.json()["result"]["parts"] == [{"kind": "text", "text": "Order number?"}]
    assert second.json()["result"]["parts"] == [{"kind": "text", "text": "Thanks."}]
    assert second.json()["result"]["contextId"] == "ctx-1"
    assert agent.model.requests[1]["body"]["messages"][0] == {
        "role": "user",
        "content": "Refund please",
    }
    assert [r["conversation_id"] for r in recorded] == ["ctx-1", "ctx-1"]


async def test_a2a_without_a_context_starts_one(make_native_agent):
    async with make_native_agent(replies=["Hi"]) as agent:
        r = await agent.client.post("/a2a", json=a2a_message("Hello"), headers=agent.auth)
        recorded = await agent.runs()
    context_id = r.json()["result"]["contextId"]
    assert context_id
    assert recorded[0]["conversation_id"] == context_id


async def test_a2a_rejects_bad_messages(make_native_agent):
    async with make_native_agent() as agent:
        empty = await agent.client.post("/a2a", json=a2a_message("  "), headers=agent.auth)
        long_ctx = await agent.client.post(
            "/a2a", json=a2a_message("hi", "c" * 201), headers=agent.auth
        )
    assert "error" in empty.json()
    assert "at most 200" in long_ctx.json()["error"]["message"]
    assert agent.model.requests == []


async def test_mcp_and_a2a_honour_user_header(make_native_agent):
    async with make_native_agent(replies=["x", "y"]) as agent:
        a = user(agent, "a")
        cid = (await agent.client.post("/v1/conversations", headers=a)).json()["conversation_id"]
        as_b = dataclasses.replace(agent, auth=user(agent, "b"))
        async with as_b.mcp() as c:
            denied = await c.call_tool("send_message", {"message": "hi", "conversation_id": cid})
        assert denied.is_error
        r = await agent.client.post("/a2a", json=a2a_message("hi", "ctx-a"), headers=a)
        assert r.json()["result"]["parts"][0]["text"] == "x"
        run = await agent.app.state.runner.get(
            (await agent.client.get("/v1/runs", headers=a)).json()["runs"][0]["id"], "a"
        )
        other = await agent.client.post(
            "/a2a", json=a2a_message("hi", "ctx-a"), headers=user(agent, "b")
        )
    assert run.user_id == "a"
    assert "error" in other.json()


async def test_chat_unexpected_error_is_a_failed_run_on_every_surface(make_native_agent):
    async with make_native_agent() as agent:
        agent.break_model()
        cid = (await agent.client.post("/v1/conversations", headers=agent.auth)).json()[
            "conversation_id"
        ]
        rest = await agent.client.post(
            f"/v1/conversations/{cid}/messages", json={"message": "a"}, headers=agent.auth
        )
        async with agent.mcp() as mcp:
            tool = await mcp.call_tool("send_message", {"message": "b"})
        a2a = await agent.a2a("c", "ctx-1")
        recorded = await agent.runs()
    assert rest.status_code == 200
    assert rest.json()["status"] == "failed" and rest.json()["error"] == UNEXPECTED
    assert tool.is_error and tool.content[0].text.endswith(UNEXPECTED)
    assert a2a["error"]["message"] == UNEXPECTED
    assert [(r["input"], r["status"], r["error"]) for r in recorded] == [
        ("c", "failed", UNEXPECTED),
        ("b", "failed", UNEXPECTED),
        ("a", "failed", UNEXPECTED),
    ]


@pytest.mark.parametrize("text,message", [("x" * 100_001, TOO_LONG), ("   ", EMPTY)])
async def test_chat_bad_input_is_rejected_on_every_surface(make_native_agent, text, message):
    async with make_native_agent() as agent:
        cid = (await agent.client.post("/v1/conversations", headers=agent.auth)).json()[
            "conversation_id"
        ]
        run = await agent.client.post("/v1/runs", json={"input": text}, headers=agent.auth)
        msg = await agent.client.post(
            f"/v1/conversations/{cid}/messages", json={"message": text}, headers=agent.auth
        )
        async with agent.mcp() as mcp:
            tool = await mcp.call_tool("send_message", {"message": text})
        a2a = await agent.a2a(text, "ctx-1")
        recorded = await agent.runs()
    assert (run.status_code, run.json()["detail"]) == (422, message)
    assert (msg.status_code, msg.json()["detail"]) == (422, message)
    assert tool.is_error and tool.content[0].text.endswith(message)
    assert a2a["error"]["message"] == message
    assert recorded == []
    assert agent.model.requests == []


# ---- io ----


@io
async def test_mcp_lists_and_calls_run(make_native_agent):
    async with make_native_agent(replies=["Total: 12"]) as agent:
        async with agent.mcp() as mcp:
            tools = (await mcp.list_tools()).tools
            result = await mcp.call_tool("run", {"input": "Receipt..."})
        recorded = await agent.runs()
    assert [t.name for t in tools] == ["run"]
    assert tools[0].input_schema["required"] == ["input"]
    assert "small online shop" in tools[0].description
    assert not result.is_error
    assert result.content[0].text == "Total: 12"
    assert [(r["input"], r["output"]) for r in recorded] == [("Receipt...", "Total: 12")]


@io
async def test_mcp_failed_run_is_a_tool_error(make_native_agent):
    async with make_native_agent(replies=[(500, "upstream down")]) as agent:
        async with agent.mcp() as mcp:
            result = await mcp.call_tool("run", {"input": "Receipt..."})
        recorded = await agent.runs()
    assert result.is_error
    assert "upstream down" in result.content[0].text
    assert recorded[0]["status"] == "failed"


@io
async def test_a2a_message_send_returns_the_reply(make_native_agent):
    async with make_native_agent(replies=["Total: 12"]) as agent:
        r = await agent.client.post("/a2a", json=a2a_message("Receipt..."), headers=agent.auth)
        recorded = await agent.runs()
    result = r.json()["result"]
    assert r.status_code == 200
    assert result["role"] == "agent"
    assert result["parts"] == [{"kind": "text", "text": "Total: 12"}]
    assert [(x["input"], x["output"]) for x in recorded] == [("Receipt...", "Total: 12")]
    assert recorded[0]["conversation_id"] is None


@io
async def test_a2a_failed_run_is_an_error(make_native_agent):
    async with make_native_agent(replies=[(500, "upstream down")]) as agent:
        r = await agent.client.post("/a2a", json=a2a_message("Receipt..."), headers=agent.auth)
        recorded = await agent.runs()
    body = r.json()
    assert "upstream down" in body["error"]["message"]
    assert recorded[0]["status"] == "failed"


@io
async def test_a2a_rejects_an_empty_message(make_native_agent):
    async with make_native_agent() as agent:
        r = await agent.client.post("/a2a", json=a2a_message(" "), headers=agent.auth)
    assert r.json()["error"]["message"] == "The input is empty."
    assert agent.model.requests == []


@io
async def test_io_unexpected_error_is_a_failed_run_on_every_surface(make_native_agent):
    async with make_native_agent() as agent:
        agent.break_model()
        rest = await agent.client.post("/v1/runs", json={"input": "a"}, headers=agent.auth)
        async with agent.mcp() as mcp:
            tool = await mcp.call_tool("run", {"input": "b"})
        a2a = await agent.a2a("c")
        recorded = await agent.runs()
    assert rest.status_code == 200
    assert rest.json()["status"] == "failed" and rest.json()["error"] == UNEXPECTED
    assert tool.is_error and tool.content[0].text.endswith(UNEXPECTED)
    assert a2a["error"]["message"] == UNEXPECTED
    assert [(r["input"], r["status"], r["error"]) for r in recorded] == [
        ("c", "failed", UNEXPECTED),
        ("b", "failed", UNEXPECTED),
        ("a", "failed", UNEXPECTED),
    ]


@io
@pytest.mark.parametrize("text,message", [("x" * 100_001, TOO_LONG), (" \n\t ", EMPTY)])
async def test_io_bad_input_is_rejected_on_every_surface(make_native_agent, text, message):
    async with make_native_agent() as agent:
        rest = await agent.client.post("/v1/runs", json={"input": text}, headers=agent.auth)
        async with agent.mcp() as mcp:
            tool = await mcp.call_tool("run", {"input": text})
        a2a = await agent.a2a(text)
        recorded = await agent.runs()
    assert rest.status_code == 422
    assert rest.json()["detail"] == message
    assert tool.is_error and tool.content[0].text.endswith(message)
    assert a2a["error"]["message"] == message
    assert recorded == []
    assert agent.model.requests == []


# ---- both ----


@both
async def test_mcp_and_a2a_need_the_key(make_native_agent):
    async with make_native_agent() as agent:
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        wrong = {"Authorization": "Bearer nope"}
        codes = [
            (await agent.client.post("/mcp", json=ping)).status_code,
            (await agent.client.post("/a2a", json=a2a_message("hi"))).status_code,
            (await agent.client.post("/a2a", json=a2a_message("hi"), headers=wrong)).status_code,
            (await agent.client.post("/mcp", json=ping, headers=wrong)).status_code,
            (await agent.client.post("/mcp/", json=ping)).status_code,
            (await agent.client.post("/a2a/", json=ping)).status_code,
        ]
    assert codes == [401] * 6
    assert agent.model.requests == []


@both
async def test_agent_card_is_public(make_native_agent):
    async with make_native_agent() as agent:
        r = await agent.client.get("/.well-known/agent-card.json")
    card = r.json()
    assert r.status_code == 200
    assert card["name"] == "Refund helper"
    assert card["description"] == "Answers refund questions for customers of a small online shop."
    assert card["url"] == "http://agent.test/a2a"
    assert len(card["skills"]) == 1
    assert card["skills"][0]["id"] == agent.config.template
    assert card["securitySchemes"]["bearer"]["scheme"] == "bearer"
    assert card["security"] == [{"bearer": []}]


@both
async def test_card_uses_public_url_when_set(make_native_agent):
    async with make_native_agent(public_url="https://agents.example.com/refund/") as agent:
        card = (await agent.client.get("/.well-known/agent-card.json")).json()
    assert card["url"] == "https://agents.example.com/refund/a2a"


@both
async def test_card_version_is_the_plan_version_else_1(make_native_agent):
    from zerolag.agents.a2a import agent_card

    async with make_native_agent() as agent:
        card = (await agent.client.get("/.well-known/agent-card.json")).json()
        config = agent.config
    assert config.plan_version is not None and card["version"] == str(config.plan_version)
    unversioned = agent_card(dataclasses.replace(config, plan_version=None), "/a2a")
    assert unversioned.version == "1"


@io
async def test_card_output_mode_follows_the_format(make_native_agent):
    async with make_native_agent(prd={"outputFormat": "json"}) as agent:
        card = (await agent.client.get("/.well-known/agent-card.json")).json()
    async with make_native_agent() as agent:
        plain = (await agent.client.get("/.well-known/agent-card.json")).json()
    assert card["defaultOutputModes"] == ["application/json"]
    assert plain["defaultOutputModes"] == ["text/plain"]


@both
async def test_mcp_runs_the_tool_loop(make_native_agent, template_name):
    replies = [wants(tool_use("web_search", {"query": "refunds"})), "Found it."]
    async with make_native_agent(replies=replies, tools=TOOLS) as agent:
        async with agent.mcp() as mcp:
            if template_name == "chat":
                result = await mcp.call_tool("send_message", {"message": "Refund policy?"})
                reply = result.structured_content["reply"]
            else:
                result = await mcp.call_tool("run", {"input": "Refund policy?"})
                reply = result.content[0].text
        runs = await agent.runs()
    assert not result.is_error
    assert reply == "Found it."
    assert agent.gateway.names() == ["web_search"]
    assert agent.gateway.requests[0]["headers"]["x-zerolag-run-id"] == runs[0]["id"]
    assert runs[0]["tool_calls"][0]["name"] == "web_search"


@both
async def test_a2a_runs_the_tool_loop(make_native_agent):
    replies = [wants(tool_use("web_search", {"query": "refunds"})), "Found it via A2A."]
    async with make_native_agent(replies=replies, tools=TOOLS) as agent:
        r = await agent.client.post("/a2a", json=a2a_message("Refund policy?"), headers=agent.auth)
        runs = await agent.runs()
    assert "Found it via A2A." in json.dumps(r.json())
    assert agent.gateway.names() == ["web_search"]
    assert runs[0]["tool_calls"][0]["name"] == "web_search"
