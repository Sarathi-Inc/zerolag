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


async def test_mcp_lists_and_calls_run(make_agent):
    async with make_agent(replies=["Total: 12"]) as agent:
        async with mcp_session(agent) as mcp:
            tools = (await mcp.list_tools()).tools
            result = await mcp.call_tool("run", {"input": "Receipt..."})
        recorded = await runs(agent)
    assert [t.name for t in tools] == ["run"]
    assert tools[0].input_schema["required"] == ["input"]
    assert "small online shop" in tools[0].description
    assert not result.is_error
    assert result.content[0].text == "Total: 12"
    assert [(r["input"], r["output"]) for r in recorded] == [("Receipt...", "Total: 12")]


async def test_mcp_failed_run_is_a_tool_error(make_agent):
    async with make_agent(replies=[(500, "upstream down")]) as agent:
        async with mcp_session(agent) as mcp:
            result = await mcp.call_tool("run", {"input": "Receipt..."})
        recorded = await runs(agent)
    assert result.is_error
    assert "upstream down" in result.content[0].text
    assert recorded[0]["status"] == "failed"


async def test_mcp_and_a2a_need_the_key(make_agent):
    async with make_agent() as agent:
        mcp = await agent.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        a2a = await agent.client.post("/a2a", json=message_send("hi"))
        wrong = await agent.client.post(
            "/a2a", json=message_send("hi"), headers={"Authorization": "Bearer nope"}
        )
    assert [mcp.status_code, a2a.status_code, wrong.status_code] == [401, 401, 401]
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


async def test_a2a_message_send_returns_the_reply(make_agent):
    async with make_agent(replies=["Total: 12"]) as agent:
        r = await agent.client.post("/a2a", json=message_send("Receipt..."), headers=agent.auth)
        recorded = await runs(agent)
    result = r.json()["result"]
    assert r.status_code == 200
    assert result["role"] == "agent"
    assert result["parts"] == [{"kind": "text", "text": "Total: 12"}]
    assert [(x["input"], x["output"]) for x in recorded] == [("Receipt...", "Total: 12")]


async def test_a2a_failed_run_is_an_error(make_agent):
    async with make_agent(replies=[(500, "upstream down")]) as agent:
        r = await agent.client.post("/a2a", json=message_send("Receipt..."), headers=agent.auth)
        recorded = await runs(agent)
    body = r.json()
    assert "upstream down" in body["error"]["message"]
    assert recorded[0]["status"] == "failed"


async def test_a2a_rejects_an_empty_message(make_agent):
    async with make_agent() as agent:
        r = await agent.client.post("/a2a", json=message_send(" "), headers=agent.auth)
    assert r.json()["error"]["message"] == "The input is empty."
    assert agent.model.requests == []
