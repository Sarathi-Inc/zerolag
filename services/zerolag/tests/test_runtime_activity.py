"""Activity: an agent's real runs, read server-side from its own run history (GET /v1/runs)
with its key; and the deployed agent's persistent data volume."""

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from test_generate_runner import Upstream
from test_runtime_deploy import (
    agents,  # noqa: F401 - fixture
    bearer,
    deploy_now,
    deployed,
    login,
    public_client,
    ready_project,
)

from zerolag.runtime import activity, deploy

NAME = "zl-deployed-refund-helper"
EMPTY = {"source": None, "runs": [], "nextCursor": None, "error": None}
FIELDS = {
    "id",
    "createdAt",
    "status",
    "input",
    "output",
    "model",
    "inputTokens",
    "outputTokens",
    "latencyMs",
    "error",
    "conversationId",
    "toolCalls",
    "truncated",
}


async def rest_run(app, key: str, text: str) -> dict:
    async with public_client(app) as pub:
        r = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": text}, headers=bearer(key)
        )
    assert r.status_code == 200, r.text
    return r.json()


def fake_agent(handler) -> FastAPI:
    """An agent whose GET /v1/runs answers whatever `handler(request)` returns."""
    bad = FastAPI()

    @bad.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @bad.get("/v1/runs")
    async def runs(request: Request) -> Any:
        return handler(request)

    @bad.get("/v1/runs/{run_id}")
    async def one(run_id: str, request: Request) -> Any:
        return handler(request)

    return bad


def run_dict(i: int, size: int = 10) -> dict:
    return {
        "id": f"run_{i}",
        "created_at": "2026-11-28T10:00:00+00:00",
        "status": "succeeded",
        "input": "i" * size,
        "output": "o" * size,
        "model": "anthropic/claude-haiku-5-5",
        "input_tokens": 3,
        "output_tokens": 4,
        "latency_ms": 5,
        "error": None,
        "conversation_id": None,
    }


# --- source ---------------------------------------------------------------------------------


async def test_runs_from_the_deployed_agent(app, upstream_mock, fake_target, agents):  # noqa: F811
    c, _, pid, out = await deployed(app, upstream_mock)
    key = out["apiKey"]
    first = await rest_run(app, key, "I want my money back")
    second = await rest_run(app, key, "Order 123 never arrived")

    r = await c.get(f"/api/projects/{pid}/runs")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "deployed"
    assert body["nextCursor"] is None
    assert [run["id"] for run in body["runs"]] == [
        second["run_id"],
        first["run_id"],
    ]  # newest first
    run = body["runs"][1]
    assert set(run) == FIELDS
    assert run["input"] == "I want my money back"
    assert run["output"] == first["output"]
    assert run["status"] == "succeeded"
    assert run["inputTokens"] > 0 and run["outputTokens"] > 0
    assert run["truncated"] is False
    # The key and the model token never reach the browser.
    assert key not in r.text
    assert fake_target.containers[NAME].env["MODEL_API_KEY"] not in r.text

    page = (await c.get(f"/api/projects/{pid}/runs", params={"limit": 1})).json()
    assert [x["id"] for x in page["runs"]] == [second["run_id"]]
    assert page["nextCursor"]
    rest = (
        await c.get(f"/api/projects/{pid}/runs", params={"limit": 1, "cursor": page["nextCursor"]})
    ).json()
    assert [x["id"] for x in rest["runs"]] == [first["run_id"]] and rest["nextCursor"] is None

    one = await c.get(f"/api/projects/{pid}/runs/{first['run_id']}")
    assert one.status_code == 200, one.text
    assert set(one.json()) == FIELDS
    assert one.json()["id"] == first["run_id"]
    assert one.json()["input"] == "I want my money back"
    missing = await c.get(f"/api/projects/{pid}/runs/run_nope")
    assert missing.status_code == 404
    await c.aclose()


async def test_runs_from_a_test_session(app, upstream_mock, agents):  # noqa: F811
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200, r.text

    body = (await c.get(f"/api/projects/{pid}/runs")).json()
    assert body["source"] == "test"
    assert [x["id"] for x in body["runs"]] == [r.json()["run_id"]]
    assert app.state.preview_keys[pid] not in json.dumps(body)

    # The session ends: its history goes with it.
    await c.delete(f"/api/projects/{pid}/preview")
    assert (await c.get(f"/api/projects/{pid}/runs")).json() == EMPTY
    gone = await c.get(f"/api/projects/{pid}/runs/{r.json()['run_id']}")
    assert gone.status_code == 409
    assert gone.json()["detail"] == activity.NO_SOURCE_MESSAGE
    await c.aclose()


async def test_deployed_is_preferred_over_a_test_session(app, upstream_mock, agents):  # noqa: F811
    c, _, pid, out = await deployed(app, upstream_mock)
    deployed_run = await rest_run(app, out["apiKey"], "I want my money back")
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "Can I sue you?"})
    assert r.status_code == 200, r.text

    body = (await c.get(f"/api/projects/{pid}/runs")).json()
    assert body["source"] == "deployed"
    assert [x["id"] for x in body["runs"]] == [deployed_run["run_id"]]

    # Undeployed: the test session is what's left.
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    body = (await c.get(f"/api/projects/{pid}/runs")).json()
    assert body["source"] == "test"
    assert [x["id"] for x in body["runs"]] == [r.json()["run_id"]]
    await c.aclose()


async def test_empty_when_nothing_runs(app):
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    r = await c.get(f"/api/projects/{pid}/runs")
    assert r.status_code == 200
    assert r.json() == EMPTY
    await c.aclose()


async def test_a_deployed_container_with_a_wrong_key_is_not_read(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    """The key is read back from the container and checked against the stored hash."""
    c, _, pid, _ = await deployed(app, upstream_mock)
    seen: list[str | None] = []
    fake_target.containers[NAME].env["AGENT_API_KEY"] = "zla_not_the_key"
    fake_target.containers[NAME].app = fake_agent(
        lambda req: seen.append(req.headers.get("authorization")) or {"runs": []}
    )
    assert (await c.get(f"/api/projects/{pid}/runs")).json() == EMPTY
    assert seen == []  # never called with a key that isn't the agent's
    await c.aclose()


async def test_another_user_gets_404(app, upstream_mock, agents):  # noqa: F811
    c, _, pid, out = await deployed(app, upstream_mock)
    run = await rest_run(app, out["apiKey"], "I want my money back")
    other, _ = await login(app)
    assert (await other.get(f"/api/projects/{pid}/runs")).status_code == 404
    assert (await other.get(f"/api/projects/{pid}/runs/{run['run_id']}")).status_code == 404
    await other.aclose()
    await c.aclose()


@pytest.mark.parametrize(
    "query",
    [{"limit": 0}, {"limit": 101}, {"cursor": "abc"}, {"cursor": "1" * 19}, {"cursor": "-1"}],
)
async def test_bad_paging_is_400_or_422(app, query):
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    r = await c.get(f"/api/projects/{pid}/runs", params=query)
    assert r.status_code in (400, 422), r.text
    await c.aclose()


# --- a misbehaving agent (Review Focus 2) ---------------------------------------------------


async def _bad_deployed(app, upstream_mock, fake_target, handler) -> tuple[httpx.AsyncClient, str]:
    c, _, pid, _ = await deployed(app, upstream_mock)
    fake_target.containers[NAME].app = fake_agent(handler)
    return c, pid


@pytest.mark.parametrize(
    "reply",
    [
        PlainTextResponse("not json at all"),
        PlainTextResponse("[" * 100_000),  # deeply nested: never a RecursionError 500
        PlainTextResponse("oops", status_code=500),
        PlainTextResponse("no", status_code=401),
        {"runs": "not a list"},
        ["runs"],
        {"nope": []},
        "a string",
        None,
    ],
)
async def test_malformed_run_lists_are_an_error_not_a_500(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811 - the imported fixture
    reply,
):
    c, pid = await _bad_deployed(app, upstream_mock, fake_target, lambda _req: reply)
    r = await c.get(f"/api/projects/{pid}/runs")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "source": "deployed",
        "runs": [],
        "nextCursor": None,
        "error": activity.UNREADABLE_MESSAGE,
    }
    one = await c.get(f"/api/projects/{pid}/runs/run_1")
    assert one.status_code == 502, one.text
    await c.aclose()


async def test_a_huge_run_list_is_capped_and_truncated(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    big = [run_dict(i, size=20_000) for i in range(500)]
    c, pid = await _bad_deployed(
        app, upstream_mock, fake_target, lambda _req: {"runs": big, "next_cursor": "42"}
    )
    r = await c.get(f"/api/projects/{pid}/runs", params={"limit": 100})
    assert r.status_code == 200
    body = r.json()
    assert len(body["runs"]) == 100
    assert body["nextCursor"] == "42"
    for run in body["runs"]:
        assert len(run["input"].encode()) <= activity.LIST_FIELD_MAX
        assert len(run["output"].encode()) <= activity.LIST_FIELD_MAX
        assert run["truncated"] is True
    # The default page is 20, whatever the agent sends.
    assert len((await c.get(f"/api/projects/{pid}/runs")).json()["runs"]) == 20
    await c.aclose()


async def test_odd_runs_are_cleaned_or_dropped(app, upstream_mock, fake_target, agents):  # noqa: F811
    good = run_dict(1)
    multibyte = {**run_dict(2), "output": "é" * 5000, "input": {"structured": True}}
    wrong_types = {
        **run_dict(3),
        "input_tokens": "lots",
        "output_tokens": True,
        "latency_ms": -5,
        "status": 7,
        "error": {"x": 1},
        "conversation_id": 9,
        "created_at": None,
        "model": ["m"],
    }
    runs = [good, "junk", None, {"no": "id"}, {**run_dict(9), "id": 12}, multibyte, wrong_types]
    c, pid = await _bad_deployed(
        app,
        upstream_mock,
        fake_target,
        lambda _req: {"runs": runs, "next_cursor": "not-a-cursor"},
    )
    body = (await c.get(f"/api/projects/{pid}/runs")).json()
    assert [x["id"] for x in body["runs"]] == ["run_1", "run_2", "run_3"]
    assert body["nextCursor"] is None
    _, two, three = body["runs"]
    assert two["input"] == '{"structured": true}'
    assert len(two["output"].encode()) <= activity.LIST_FIELD_MAX
    assert two["output"].strip("é") == ""  # cut on a character boundary
    assert three == {
        "id": "run_3",
        "createdAt": None,
        "status": None,
        "input": "iiiiiiiiii",
        "output": "oooooooooo",
        "model": None,
        "inputTokens": None,
        "outputTokens": None,
        "latencyMs": None,
        "error": None,
        "conversationId": None,
        "toolCalls": [],
        "truncated": False,
    }
    await c.aclose()


async def test_the_detail_keeps_up_to_64kb_per_field(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    c, pid = await _bad_deployed(
        app, upstream_mock, fake_target, lambda _req: run_dict(1, size=100_000)
    )
    r = await c.get(f"/api/projects/{pid}/runs/run_1")
    assert r.status_code == 200, r.text
    run = r.json()
    assert len(run["input"].encode()) == activity.DETAIL_FIELD_MAX
    assert run["truncated"] is True

    fake_target.containers[NAME].app = fake_agent(lambda _req: run_dict(1, size=50_000))
    run = (await c.get(f"/api/projects/{pid}/runs/run_1")).json()
    assert run["input"] == "i" * 50_000 and run["truncated"] is False

    # A reply for another run, or none at all, is not passed on.
    fake_target.containers[NAME].app = fake_agent(lambda _req: run_dict(2))
    assert (await c.get(f"/api/projects/{pid}/runs/run_1")).status_code == 502
    await c.aclose()


async def test_an_agent_that_echoes_its_key_is_withheld(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    c, _, pid, out = await deployed(app, upstream_mock)
    key = out["apiKey"]
    fake_target.containers[NAME].app = fake_agent(
        lambda _req: {"runs": [{**run_dict(1), "output": key}]}
    )
    r = await c.get(f"/api/projects/{pid}/runs")
    assert r.status_code == 200
    assert key not in r.text
    assert r.json()["error"] == activity.UNREADABLE_MESSAGE
    await c.aclose()


async def test_an_unreachable_agent_is_an_error_not_a_500(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    c, _, pid, _ = await deployed(app, upstream_mock)
    fake_target.containers[NAME].app = None  # the transport refuses the connection
    r = await c.get(f"/api/projects/{pid}/runs")
    assert r.status_code == 200
    assert r.json()["error"] == activity.UNREADABLE_MESSAGE
    await c.aclose()


# --- the data volume ------------------------------------------------------------------------


async def test_the_deployed_agent_gets_its_data_volume(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    c, owner, pid, _ = await deployed(app, upstream_mock)
    assert fake_target.containers[NAME].volumes == {"zl-data-refund-helper": "/agent/data"}
    assert fake_target.volumes == {
        "zl-data-refund-helper": {
            "zerolag.managed": "true",
            "zerolag.owner": owner,
            "zerolag.project": pid,
            "zerolag.role": "deployed",
        }
    }
    # Previews keep no history across sessions: no volume.
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    assert fake_target.containers["zl-preview-refund-helper"].volumes == {}

    # A redeploy, and an undeploy then deploy, keep the same volume.
    _, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running", shown
    assert fake_target.containers[NAME].volumes == {"zl-data-refund-helper": "/agent/data"}
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    assert "zl-data-refund-helper" in fake_target.volumes  # never removed
    _, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running", shown
    assert fake_target.containers[NAME].volumes == {"zl-data-refund-helper": "/agent/data"}
    assert list(fake_target.volumes) == ["zl-data-refund-helper"]
    await deploy.settle(app, pid)
    await c.aclose()


# --- tool calls -----------------------------------------------------------------------------


def tool_call(i: int, **over: Any) -> dict:
    return {
        "name": "web_search",
        "input": {"query": f"q{i}"},
        "ok": True,
        "error": None,
        "provider": "searxng",
        "latency_ms": 12,
        "called": True,
        "cost_usd": 0.004,
        **over,
    }


async def test_tool_calls_are_passed_through(app, upstream_mock, fake_target, agents):  # noqa: F811
    calls = [
        tool_call(1),
        tool_call(2, name="read_page", ok=False, error="The page couldn't be read.", provider=None),
    ]
    c, pid = await _bad_deployed(
        app,
        upstream_mock,
        fake_target,
        lambda _req: (
            {"runs": [{**run_dict(1), "tool_calls": calls}]}
            if _req.url.path == "/v1/runs"
            else {**run_dict(1), "tool_calls": calls}
        ),
    )
    [run] = (await c.get(f"/api/projects/{pid}/runs")).json()["runs"]
    expected = [
        {
            "name": "web_search",
            "input": '{"query": "q1"}',
            "ok": True,
            "error": None,
            "provider": "searxng",
            "latencyMs": 12,
            "costUsd": 0.004,
        },
        {
            "name": "read_page",
            "input": '{"query": "q2"}',
            "ok": False,
            "error": "The page couldn't be read.",
            "provider": None,
            "latencyMs": 12,
            "costUsd": 0.004,
        },
    ]
    assert run["toolCalls"] == expected
    assert run["truncated"] is False
    one = (await c.get(f"/api/projects/{pid}/runs/run_1")).json()
    assert one["toolCalls"] == expected
    await c.aclose()


async def test_tool_calls_are_cleaned_and_truncated(app, upstream_mock, fake_target, agents):  # noqa: F811
    big = {"query": "x" * 5000}
    calls = [
        tool_call(1, input=big),
        "junk",
        None,
        tool_call(2, name=7, ok="yes", latency_ms=-1, provider=["p"], error={"x": 1}, cost_usd=-1),
        *[tool_call(i) for i in range(3, 40)],
    ]
    c, pid = await _bad_deployed(
        app,
        upstream_mock,
        fake_target,
        lambda _req: (
            {"runs": [{**run_dict(1), "tool_calls": calls}]}
            if _req.url.path == "/v1/runs"
            else {**run_dict(1), "tool_calls": calls}
        ),
    )
    [run] = (await c.get(f"/api/projects/{pid}/runs")).json()["runs"]
    assert len(run["toolCalls"]) == activity.TOOL_CALLS_MAX
    first, odd = run["toolCalls"][0], run["toolCalls"][1]
    assert len(first["input"].encode()) == activity.LIST_TOOL_INPUT_MAX
    assert run["truncated"] is True
    assert odd == {
        "name": None,
        "input": '{"query": "q2"}',
        "ok": None,
        "error": None,
        "provider": None,
        "latencyMs": None,
        "costUsd": None,
    }
    one = (await c.get(f"/api/projects/{pid}/runs/run_1")).json()
    assert len(one["toolCalls"][0]["input"].encode()) == activity.DETAIL_TOOL_INPUT_MAX

    # Not a list: no tool calls.
    fake_target.containers[NAME].app = fake_agent(
        lambda _req: {"runs": [{**run_dict(1), "tool_calls": "lots"}]}
    )
    [run] = (await c.get(f"/api/projects/{pid}/runs")).json()["runs"]
    assert run["toolCalls"] == []
    await c.aclose()
