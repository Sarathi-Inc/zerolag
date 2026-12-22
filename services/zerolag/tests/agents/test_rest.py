"""The REST surface of native chat and io agents (ported from templates/{chat,io}/tests/test_rest.py;
the package-file checks are gone: nothing is written to disk)."""

import json

import pytest
from sqlalchemy import select

from zerolag.agents.models import NativeRun
from zerolag.agents.version import RUNTIME_VERSION

JSON_PRD = {
    "outputFormat": "json",
    "outputSchema": {
        "type": "object",
        "required": ["total"],
        "properties": {"total": {"type": "number"}},
    },
}

both = pytest.mark.parametrize("template_name", ["chat", "io"])


# ---- both templates ----


@both
async def test_health_needs_no_key(make_native_agent):
    async with make_native_agent() as agent:
        r = await agent.client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@both
async def test_runs_need_the_key(make_native_agent):
    async with make_native_agent() as agent:
        missing = await agent.client.post("/v1/runs", json={"input": "hi"})
        wrong = await agent.client.post(
            "/v1/runs", json={"input": "hi"}, headers={"Authorization": "Bearer nope"}
        )
        listing = await agent.client.get("/v1/runs")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert wrong.status_code == 401
    assert listing.status_code == 401
    assert agent.model.requests == []


@both
async def test_post_run_succeeds_and_is_recorded(make_native_agent):
    async with make_native_agent(replies=["Total: 12"]) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt..."}, headers=agent.auth)
        body = r.json()
        got = await agent.client.get(f"/v1/runs/{body['run_id']}", headers=agent.auth)
    assert r.status_code == 200
    assert body["status"] == "succeeded"
    assert body["output"] == "Total: 12"
    assert body["run_id"].startswith("run_")

    sent = agent.model.requests[0]
    assert sent["body"]["model"] == "claude-haiku-5-5"
    assert sent["body"]["messages"] == [{"role": "user", "content": "Receipt..."}]
    assert "small online shop" in sent["body"]["system"]
    assert "test-model-key" in (
        sent["headers"].get("x-api-key", "") + sent["headers"].get("authorization", "")
    )

    run = got.json()
    assert run["id"] == body["run_id"]
    assert run["status"] == "succeeded"
    assert run["input"] == "Receipt..."
    assert run["output"] == "Total: 12"
    assert run["model"] == "anthropic/claude-haiku-5-5"
    assert run["input_tokens"] == 11 and run["output_tokens"] == 7
    assert run["latency_ms"] >= 0
    assert run["error"] is None
    assert run["conversation_id"] is None
    assert run["created_at"]


@both
async def test_runs_are_in_postgres(make_native_agent, app):
    async with make_native_agent(replies=["ok"]) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "hi"}, headers=agent.auth)
    async with app.state.sessionmaker() as db:
        row = (
            await db.execute(select(NativeRun).where(NativeRun.id == r.json()["run_id"]))
        ).scalar_one()
    assert (row.project_id, row.env, row.session) == (
        agent.scope.project_id,
        "check",
        agent.scope.session,
    )
    assert row.build_id == "build_test"
    assert row.runtime_version == RUNTIME_VERSION == "agents-1"
    assert json.loads(row.input_json) == "hi" and row.output == "ok"


@both
async def test_unknown_run_is_404(make_native_agent):
    async with make_native_agent() as agent:
        r = await agent.client.get("/v1/runs/run_nope", headers=agent.auth)
    assert r.status_code == 404


@both
async def test_input_must_be_a_non_empty_string(make_native_agent):
    async with make_native_agent() as agent:
        empty = await agent.client.post("/v1/runs", json={"input": ""}, headers=agent.auth)
        wrong = await agent.client.post("/v1/runs", json={"input": 3}, headers=agent.auth)
    assert empty.status_code == 422
    assert wrong.status_code == 422
    assert agent.model.requests == []


@both
async def test_history_paginates_newest_first(make_native_agent):
    async with make_native_agent() as agent:
        ids = []
        for i in range(5):
            r = await agent.client.post("/v1/runs", json={"input": f"n{i}"}, headers=agent.auth)
            ids.append(r.json()["run_id"])
        page1 = (await agent.client.get("/v1/runs?limit=2", headers=agent.auth)).json()
        page2 = (
            await agent.client.get(
                f"/v1/runs?limit=2&cursor={page1['next_cursor']}", headers=agent.auth
            )
        ).json()
        page3 = (
            await agent.client.get(
                f"/v1/runs?limit=2&cursor={page2['next_cursor']}", headers=agent.auth
            )
        ).json()
        bad = await agent.client.get("/v1/runs?cursor=zzz", headers=agent.auth)
        too_many = await agent.client.get("/v1/runs?limit=1000", headers=agent.auth)
    newest_first = list(reversed(ids))
    assert [r["id"] for r in page1["runs"]] == newest_first[0:2]
    assert [r["id"] for r in page2["runs"]] == newest_first[2:4]
    assert [r["id"] for r in page3["runs"]] == newest_first[4:5]
    assert page3["next_cursor"] is None
    assert page1["runs"][0]["input"] == "n4"
    assert bad.status_code == 400
    assert too_many.status_code == 422


@both
async def test_model_error_is_a_failed_run(make_native_agent):
    async with make_native_agent(replies=[(429, "Daily spend cap reached")]) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "hi"}, headers=agent.auth)
        listed = (await agent.client.get("/v1/runs", headers=agent.auth)).json()
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "failed"
    assert body["output"] is None
    assert "429" in body["error"] and "Daily spend cap reached" in body["error"]
    assert listed["runs"][0]["status"] == "failed"


async def test_a_scope_sees_only_its_own_runs(make_native_agent):
    async with make_native_agent(replies=["a"]) as one, make_native_agent(replies=["b"]) as two:
        await one.client.post("/v1/runs", json={"input": "hi"}, headers=one.auth)
        mine = (await one.client.get("/v1/runs?allUsers=true", headers=one.auth)).json()["runs"]
        theirs = (await two.client.get("/v1/runs?allUsers=true", headers=two.auth)).json()["runs"]
    assert len(mine) == 1 and theirs == []


# ---- chat ----


async def test_chat_everything_else_needs_the_key(make_native_agent):
    async with make_native_agent("chat") as agent:
        runs = await agent.client.post("/v1/runs", json={"input": "hi"})
        conv = await agent.client.post("/v1/conversations")
        msg = await agent.client.post("/v1/conversations/conv_x/messages", json={"message": "hi"})
    assert [runs.status_code, conv.status_code, msg.status_code] == [401, 401, 401]
    assert agent.model.requests == []


async def test_chat_post_run_succeeds(make_native_agent):
    async with make_native_agent("chat", replies=["What's your order number?"]) as agent:
        r = await agent.client.post(
            "/v1/runs", json={"input": "I want a refund"}, headers=agent.auth
        )
        run = (await agent.client.get(f"/v1/runs/{r.json()['run_id']}", headers=agent.auth)).json()
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"
    assert r.json()["output"] == "What's your order number?"
    assert r.json()["conversation_id"] is None
    assert run["conversation_id"] is None
    assert agent.model.requests[0]["body"]["messages"] == [
        {"role": "user", "content": "I want a refund"}
    ]


async def test_conversation_sends_prior_messages(make_native_agent):
    replies = ["What's your order number?", "Thanks, checking 123."]
    async with make_native_agent("chat", replies=replies) as agent:
        conv = await agent.client.post("/v1/conversations", headers=agent.auth)
        cid = conv.json()["conversation_id"]
        first = await agent.client.post(
            f"/v1/conversations/{cid}/messages",
            json={"message": "Refund please"},
            headers=agent.auth,
        )
        second = await agent.client.post(
            f"/v1/conversations/{cid}/messages",
            json={"message": "It's 123"},
            headers=agent.auth,
        )
        runs = (await agent.client.get("/v1/runs", headers=agent.auth)).json()["runs"]
    assert conv.status_code == 201
    assert cid.startswith("conv_")
    assert conv.json()["created_at"]
    assert first.json()["output"] == "What's your order number?"
    assert first.json()["conversation_id"] == cid
    assert second.json()["output"] == "Thanks, checking 123."
    assert agent.model.requests[1]["body"]["messages"] == [
        {"role": "user", "content": "Refund please"},
        {"role": "assistant", "content": "What's your order number?"},
        {"role": "user", "content": "It's 123"},
    ]
    assert [r["conversation_id"] for r in runs] == [cid, cid]


async def test_failed_turns_are_left_out_of_the_history(make_native_agent):
    async with make_native_agent("chat", replies=[(500, "upstream down"), "Hi there"]) as agent:
        cid = (await agent.client.post("/v1/conversations", headers=agent.auth)).json()[
            "conversation_id"
        ]
        bad = await agent.client.post(
            f"/v1/conversations/{cid}/messages", json={"message": "one"}, headers=agent.auth
        )
        await agent.client.post(
            f"/v1/conversations/{cid}/messages", json={"message": "two"}, headers=agent.auth
        )
    assert bad.json()["status"] == "failed"
    assert agent.model.requests[1]["body"]["messages"] == [{"role": "user", "content": "two"}]


async def test_unknown_conversation_is_404(make_native_agent):
    async with make_native_agent("chat") as agent:
        r = await agent.client.post(
            "/v1/conversations/conv_nope/messages", json={"message": "hi"}, headers=agent.auth
        )
        via_runs = await agent.client.post(
            "/v1/runs", json={"input": "hi", "conversation_id": "conv_nope"}, headers=agent.auth
        )
    assert r.status_code == 404
    assert r.json()["detail"] == "No conversation with that id."
    assert via_runs.status_code == 404
    assert agent.model.requests == []


# ---- io ----


async def test_io_runs_take_no_conversation(make_native_agent):
    async with make_native_agent("io", replies=["x"]) as agent:
        extra = await agent.client.post(
            "/v1/runs", json={"input": "hi", "conversation_id": "c"}, headers=agent.auth
        )
        conv = await agent.client.post("/v1/conversations", headers=agent.auth)
        ok = await agent.client.post("/v1/runs", json={"input": "hi"}, headers=agent.auth)
    assert extra.status_code == 422
    assert conv.status_code in (404, 405)
    assert "conversation_id" not in ok.json()


async def test_json_output_parses(make_native_agent):
    replies = ['```json\n{"total": 12.5}\n```']
    async with make_native_agent("io", replies=replies, prd=JSON_PRD) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt"}, headers=agent.auth)
    body = r.json()
    assert body["status"] == "succeeded"
    assert json.loads(body["output"]) == {"total": 12.5}
    system = agent.model.requests[0]["body"]["system"]
    assert "JSON" in system and '"total"' in system


async def test_invalid_json_output_is_a_failed_run(make_native_agent):
    async with make_native_agent("io", replies=["Sure! The total is 12."], prd=JSON_PRD) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt"}, headers=agent.auth)
        run = (await agent.client.get(f"/v1/runs/{r.json()['run_id']}", headers=agent.auth)).json()
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"
    assert run["status"] == "failed"
    assert run["output"] == "Sure! The total is 12."


async def test_json_not_matching_the_schema_is_a_failed_run(make_native_agent):
    async with make_native_agent("io", replies=['{"total": "twelve"}'], prd=JSON_PRD) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "Receipt"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"].startswith("The reply didn't match the output schema")


async def test_config_from_the_package(make_native_agent):
    """What test_package_files checked in agent.yaml, read through the config."""
    async with make_native_agent("io", prd=JSON_PRD) as agent:
        config = agent.config
    assert (config.name, config.template, config.model) == (
        "Refund helper",
        "io",
        "anthropic/claude-haiku-5-5",
    )
    assert config.output_format == "json"
    assert config.output_schema["required"] == ["total"]
    assert config.rules == (
        "Ask for the order number before anything else",
        "Never promise a refund",
    )


async def test_io_json_check_runs_off_the_event_loop(make_native_agent, monkeypatch):
    """The JSON check (up to a 2 s regex budget) runs in a thread: the API keeps serving
    while a slow pattern is checked."""
    import asyncio
    import time

    from zerolag.agents import output

    real = output.check
    started = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow(value, schema):
        loop.call_soon_threadsafe(started.set)
        time.sleep(0.5)  # a pattern that takes its time, blocking whoever calls it
        return real(value, schema)

    monkeypatch.setattr(output, "check", slow)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    async with make_native_agent(template="io", replies=['{"total": 3}'], prd=JSON_PRD) as agent:
        run = asyncio.create_task(
            agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
        )
        tick = asyncio.create_task(ticker())
        try:
            await asyncio.wait_for(started.wait(), 5)
            before = ticks
            r = await run
        finally:
            tick.cancel()
    assert r.status_code == 200 and r.json()["status"] == "succeeded", r.text
    assert ticks - before >= 10  # the loop went on during the 0.5 s check
