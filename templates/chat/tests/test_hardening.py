import pytest

UNEXPECTED = "Something went wrong running the agent."
TOO_LONG = "The input is too long (max 100,000 characters)."
EMPTY = "The input is empty."


async def test_unexpected_error_is_a_failed_run_on_every_surface(make_agent):
    async with make_agent() as agent:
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
async def test_bad_input_is_rejected_on_every_surface(make_agent, text, message):
    async with make_agent() as agent:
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


async def test_auth_edges(make_agent):
    async with make_agent() as agent:
        run_id = (
            await agent.client.post("/v1/runs", json={"input": "hi"}, headers=agent.auth)
        ).json()["run_id"]
        wrong = {"Authorization": "Bearer nope"}
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        codes = [
            (await agent.client.get(f"/v1/runs/{run_id}")).status_code,
            (await agent.client.get("/v1/runs")).status_code,
            (await agent.client.post("/v1/conversations")).status_code,
            (await agent.client.post("/mcp", json=ping, headers=wrong)).status_code,
            (await agent.client.post("/mcp/", json=ping)).status_code,
            (await agent.client.post("/a2a/", json=ping)).status_code,
            (await agent.client.get("/docs")).status_code,
            (await agent.client.get("/openapi.json", headers=agent.auth)).status_code,
        ]
    assert codes == [401, 401, 401, 401, 401, 401, 401, 404]


async def test_card_uses_public_url_when_set(make_agent):
    async with make_agent(settings={"public_url": "https://agents.example.com"}) as agent:
        card = (await agent.client.get("/.well-known/agent-card.json")).json()
    assert card["url"] == "https://agents.example.com/a2a"


@pytest.mark.parametrize("cursor", ["²", "1" * 19])
async def test_bad_cursor_is_400(make_agent, cursor):
    async with make_agent() as agent:
        r = await agent.client.get("/v1/runs", params={"cursor": cursor}, headers=agent.auth)
    assert r.status_code == 400
