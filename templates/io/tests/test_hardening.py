import json
import logging

import pytest

UNEXPECTED = "Something went wrong running the agent."
TOO_LONG = "The input is too long (max 100,000 characters)."
EMPTY = "The input is empty."


async def test_unexpected_error_is_a_failed_run_on_every_surface(make_agent):
    async with make_agent() as agent:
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


@pytest.mark.parametrize("text,message", [("x" * 100_001, TOO_LONG), (" \n\t ", EMPTY)])
async def test_bad_input_is_rejected_on_every_surface(make_agent, text, message):
    async with make_agent() as agent:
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


async def test_the_input_limit_is_inclusive(make_agent):
    async with make_agent() as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x" * 100_000}, headers=agent.auth)
    assert r.json()["status"] == "succeeded"


async def test_deeply_nested_json_is_a_failed_run(make_agent):
    deep = "[" * 100_000 + "]" * 100_000
    async with make_agent(replies=[deep], prd={"outputFormat": "json"}) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"


async def test_invalid_output_schema_is_a_failed_run(make_agent):
    prd = {"outputFormat": "json", "outputSchema": {"type": 12}}
    async with make_agent(replies=['{"total": 1}'], prd=prd) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"].startswith("The output schema isn't a valid JSON Schema")


async def test_truncated_text_reply_succeeds_and_is_logged(make_agent, caplog):
    reply = {"text": "A long answer that was cut", "stop_reason": "max_tokens"}
    async with make_agent(replies=[reply]) as agent:
        with caplog.at_level(logging.INFO, logger="agent.runs"):
            r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "succeeded"
    lines = [json.loads(m.getMessage()) for m in caplog.records if m.name == "agent.runs"]
    assert lines[-1]["run.truncated"] is True


async def test_truncated_json_reply_is_invalid_json(make_agent):
    reply = {"text": '{"total": 1}', "stop_reason": "max_tokens"}
    async with make_agent(replies=[reply], prd={"outputFormat": "json"}) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"


@pytest.mark.parametrize("cursor", ["²", "1" * 19, "-1", "1.5", " 1"])
async def test_bad_cursor_is_400(make_agent, cursor):
    async with make_agent() as agent:
        r = await agent.client.get("/v1/runs", params={"cursor": cursor}, headers=agent.auth)
    assert r.status_code == 400


async def test_card_uses_public_url_when_set(make_agent):
    async with make_agent(settings={"public_url": "https://agents.example.com/refund/"}) as agent:
        card = (await agent.client.get("/.well-known/agent-card.json")).json()
    assert card["url"] == "https://agents.example.com/refund/a2a"


async def test_docs_are_off(make_agent):
    async with make_agent() as agent:
        anon = [(await agent.client.get(p)).status_code for p in ["/docs", "/openapi.json"]]
        keyed = [
            (await agent.client.get(p, headers=agent.auth)).status_code
            for p in ["/docs", "/openapi.json", "/redoc"]
        ]
    assert anon == [401, 401]
    assert keyed == [404, 404, 404]


async def test_auth_edges(make_agent):
    async with make_agent() as agent:
        wrong = {"Authorization": "Bearer nope"}
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        codes = [
            (await agent.client.post("/mcp", json=ping, headers=wrong)).status_code,
            (await agent.client.post("/mcp/", json=ping)).status_code,
            (await agent.client.post("/a2a/", json=ping)).status_code,
            (await agent.client.post("/health/")).status_code,
        ]
    assert codes == [401, 401, 401, 401]
    assert agent.model.requests == []


async def test_websockets_are_refused(make_agent):
    async with make_agent() as agent:
        await agent.client.get("/health")  # builds the middleware stack
        sent = []
        called = []

        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            sent.append(message)

        auth = agent.app.middleware_stack
        while not hasattr(auth, "_expected"):
            auth = auth.app
        inner = auth.app

        async def spy(scope, receive, send):
            called.append(scope)

        auth.app = spy
        scope = {"type": "websocket", "path": "/health", "headers": [], "query_string": b""}
        await auth(scope, receive, send)
        auth.app = inner
    assert called == []
    assert sent == [{"type": "websocket.close", "code": 1008}]


async def test_slow_schema_pattern_times_out_as_a_failed_run(make_agent):
    import time

    prd = {"outputFormat": "json", "outputSchema": {"type": "string", "pattern": "(a|aa)+$"}}
    reply = json.dumps("a" * 5000 + "!")
    async with make_agent(replies=[reply], prd=prd) as agent:
        started = time.monotonic()
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
        elapsed = time.monotonic() - started
        run = (await agent.client.get(f"/v1/runs/{r.json()['run_id']}", headers=agent.auth)).json()
    assert elapsed < 5
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply couldn't be checked against the output shape in time."
    assert run["status"] == "failed"


async def test_schema_patterns_still_work(make_agent):
    prd = {
        "outputFormat": "json",
        "outputSchema": {
            "type": "object",
            "properties": {"code": {"type": "string", "pattern": "^[A-Z]{3}$"}},
            "patternProperties": {"^x_": {"type": "number"}},
        },
    }
    replies = ['{"code": "ABC", "x_n": 1}', '{"code": "abc"}', '{"x_n": "one"}']
    async with make_agent(replies=replies, prd=prd) as agent:
        results = [
            (await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)).json()
            for _ in replies
        ]
    assert [r["status"] for r in results] == ["succeeded", "failed", "failed"]
    assert results[1]["error"].startswith("The reply didn't match the output schema")


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "additionalProperties": False, "patternProperties": {"(a|aa)+$": {}}},
        {"type": "object", "patternProperties": {"(a|aa)+$": {}}, "additionalProperties": False},
        {"type": "object", "unevaluatedProperties": False, "patternProperties": {"(a|aa)+$": {}}},
        {"type": "object", "patternProperties": {"(a|aa)+$": {}}, "unevaluatedProperties": False},
    ],
)
async def test_slow_property_patterns_time_out(make_agent, schema):
    import time

    reply = json.dumps({"a" * 40 + "!": 1})
    prd = {"outputFormat": "json", "outputSchema": schema}
    async with make_agent(replies=[reply], prd=prd) as agent:
        started = time.monotonic()
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
        elapsed = time.monotonic() - started
    assert elapsed < 5
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply couldn't be checked against the output shape in time."


async def test_additional_and_unevaluated_properties_still_work(make_agent):
    schemas = [
        {"type": "object", "properties": {"a": {}}, "additionalProperties": False},
        {"type": "object", "patternProperties": {"^x_": {}}, "unevaluatedProperties": False},
    ]
    results = []
    for schema in schemas:
        replies = (
            ['{"a": 1}', '{"a": 1, "b": 2}']
            if "properties" in schema
            else ['{"x_1": 1}', '{"x_1": 1, "y": 2}']
        )
        prd = {"outputFormat": "json", "outputSchema": schema}
        async with make_agent(replies=replies, prd=prd) as agent:
            for _ in replies:
                r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
                results.append(r.json()["status"])
    assert results == ["succeeded", "failed", "succeeded", "failed"]
