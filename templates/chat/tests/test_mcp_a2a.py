from contextlib import asynccontextmanager

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


@asynccontextmanager
async def mcp_session(agent):
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=agent.app),
        base_url="http://agent.test",
        headers=agent.auth,
    )
    async with http, Client(streamable_http_client("http://agent.test/mcp", http_client=http)) as c:
        yield c


def message_send(text, context_id=None):
    message = {"role": "user", "messageId": "m-1", "parts": [{"kind": "text", "text": text}]}
    if context_id:
        message["contextId"] = context_id
    return {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": message}}


async def runs(agent):
    return (await agent.client.get("/v1/runs", headers=agent.auth)).json()["runs"]


async def test_mcp_send_message_keeps_the_conversation(make_agent):
    async with make_agent(replies=["Order number?", "Thanks."]) as agent:
        async with mcp_session(agent) as mcp:
            tools = (await mcp.list_tools()).tools
            first = await mcp.call_tool("send_message", {"message": "Refund please"})
            cid = first.structured_content["conversation_id"]
            second = await mcp.call_tool(
                "send_message", {"message": "It's 123", "conversation_id": cid}
            )
        recorded = await runs(agent)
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


async def test_mcp_unknown_conversation_is_a_tool_error(make_agent):
    async with make_agent() as agent, mcp_session(agent) as mcp:
        result = await mcp.call_tool(
            "send_message", {"message": "hi", "conversation_id": "conv_nope"}
        )
    assert result.is_error
    assert "conversation" in result.content[0].text.lower()
    assert agent.model.requests == []


async def test_mcp_and_a2a_need_the_key(make_agent):
    async with make_agent() as agent:
        mcp = await agent.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        a2a = await agent.client.post("/a2a", json=message_send("hi"))
    assert [mcp.status_code, a2a.status_code] == [401, 401]
    assert agent.model.requests == []


async def test_agent_card_is_public(make_agent):
    async with make_agent() as agent:
        r = await agent.client.get("/.well-known/agent-card.json")
    card = r.json()
    assert r.status_code == 200
    assert card["name"] == "Refund helper"
    assert card["description"] == "Answers refund questions for customers of a small online shop."
    assert card["url"] == "http://agent.test/a2a"
    assert len(card["skills"]) == 1
    assert card["securitySchemes"]["bearer"]["scheme"] == "bearer"
    assert card["security"] == [{"bearer": []}]


async def test_a2a_context_is_a_conversation(make_agent):
    async with make_agent(replies=["Order number?", "Thanks."]) as agent:
        first = await agent.client.post(
            "/a2a", json=message_send("Refund please", "ctx-1"), headers=agent.auth
        )
        second = await agent.client.post(
            "/a2a", json=message_send("It's 123", "ctx-1"), headers=agent.auth
        )
        recorded = await runs(agent)
    assert first.json()["result"]["parts"] == [{"kind": "text", "text": "Order number?"}]
    assert second.json()["result"]["parts"] == [{"kind": "text", "text": "Thanks."}]
    assert second.json()["result"]["contextId"] == "ctx-1"
    assert agent.model.requests[1]["body"]["messages"][0] == {
        "role": "user",
        "content": "Refund please",
    }
    assert [r["conversation_id"] for r in recorded] == ["ctx-1", "ctx-1"]


async def test_a2a_without_a_context_starts_one(make_agent):
    async with make_agent(replies=["Hi"]) as agent:
        r = await agent.client.post("/a2a", json=message_send("Hello"), headers=agent.auth)
        recorded = await runs(agent)
    context_id = r.json()["result"]["contextId"]
    assert context_id
    assert recorded[0]["conversation_id"] == context_id


async def test_a2a_rejects_bad_messages(make_agent):
    async with make_agent() as agent:
        empty = await agent.client.post("/a2a", json=message_send("  "), headers=agent.auth)
        long_ctx = await agent.client.post(
            "/a2a", json=message_send("hi", "c" * 201), headers=agent.auth
        )
    assert "error" in empty.json()
    assert "at most 200" in long_ctx.json()["error"]["message"]
    assert agent.model.requests == []
