"""Activity: an agent's real runs, read server-side from its own run history (GET /v1/runs)
with its key; and a deployed task agent's persistent data volume.

A chat agent deployed now runs inside Zerolag; one deployed as a container before (until its
next deploy moves it) is still read from its container, and a misbehaving container must
never break the page (`container_deployed`)."""

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select, update
from test_generate_runner import Upstream
from test_runtime_deploy import (  # noqa: F401 - fixtures
    _close_native,
    agents,
    bearer,
    container_tasks,
    deploy_now,
    deployed,
    login,
    public_client,
    ready_project,
    settings,
    task_containers,
)

from zerolag.assistant.runtime import unseal
from zerolag.runtime import activity, deploy
from zerolag.runtime.models import AgentRuntime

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


async def container_deployed(
    app, upstream_mock, fake_target
) -> tuple[httpx.AsyncClient, str, str, dict]:
    """A chat agent still running as a container, deployed before agents moved inside
    Zerolag: its record names the container, whose environment holds its key and token
    (the `agents` fixture serves the rendered agent in it)."""
    c, owner, pid, out = await deployed(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        token = unseal(rt.agent_token_sealed, app.state.settings)
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == pid)
            .values(deployed_container=NAME, agent_token_sealed=None)
        )
        await s.commit()
    env = {"AGENT_API_KEY": out["apiKey"], "MODEL_API_KEY": token}
    labels = {"zerolag.owner": owner, "zerolag.project": pid}
    await fake_target.run(NAME, "zerolag-agent/refund-helper:x", env, labels, "deployed")
    return c, owner, pid, out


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
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
    assert unseal(rt.agent_token_sealed, app.state.settings) not in r.text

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
    assert app.state.preview_keys[(pid, owner)] not in json.dumps(body)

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
    c, _, pid, _ = await container_deployed(app, upstream_mock, fake_target)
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
    c, _, pid, _ = await container_deployed(app, upstream_mock, fake_target)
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
    c, _, pid, out = await container_deployed(app, upstream_mock, fake_target)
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
    c, _, pid, _ = await container_deployed(app, upstream_mock, fake_target)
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
    container_tasks,  # noqa: F811 - the imported fixture
):
    """A task agent's container (deployed as before plan 2) keeps its history on a volume of
    its own; a chat agent runs inside Zerolag (its history is in Postgres) and its preview
    keeps none."""
    from test_runtime_preview import StubTaskAgent, _ready_task_project

    fake_target.app_factory = lambda env: StubTaskAgent()
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    _, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running", shown
    assert fake_target.containers[NAME].volumes == {"zl-data-refund-helper": "/agent/data"}
    assert fake_target.volumes == {
        "zl-data-refund-helper": {
            "zerolag.managed": "true",
            "zerolag.owner": owner,
            "zerolag.project": pid,
            "zerolag.role": "deployed",
        }
    }
    # A chat agent's previews keep no history across sessions: no volume.
    chat, _ = await ready_project(app, owner)
    assert (await c.post(f"/api/projects/{chat}/preview", json={})).status_code == 200
    assert f"zl-preview-{chat}" not in fake_target.containers  # served inside Zerolag
    assert set(fake_target.volumes) == {"zl-data-refund-helper"}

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


# --- tasks: a long-running agent's tasks, read the same way ---------------------------------

TASK_FIELDS = {
    "id",
    "status",
    "shape",
    "createdAt",
    "startedAt",
    "finishedAt",
    "usage",
    "limits",
    "progress",
    "error",
    "result",
    "truncated",
}


def task_dict(i: int, **over: Any) -> dict:
    return {
        "id": f"task_{i}",
        "status": "succeeded",
        "shape": "batch",
        "created_at": "2026-11-30T10:00:00+00:00",
        "started_at": "2026-11-30T10:00:01+00:00",
        "finished_at": "2026-11-30T10:05:00+00:00",
        "usage": {
            "tokens_in": 10,
            "tokens_out": 20,
            "cost_usd": 0.25,
            "tool_calls": 7,
            "running_s": 299.0,
        },
        "limits": {"time_minutes": 30, "tool_calls": 150, "cost_usd": 2.0},
        "progress": {
            "items_done": 3,
            "items_total": 3,
            "plan_done": 0,
            "plan_total": 0,
            "last_note": "All done",
        },
        "error": None,
        "result": {"items": 3},
        **over,
    }


def sse(events: list[tuple[int, str, str]], keepalive: bool = False) -> str:
    text = "".join(f"id: {seq}\nevent: {kind}\ndata: {data}\n\n" for seq, kind, data in events)
    return text + (": keep-alive\n\n" if keepalive else "")


class TaskAgent:
    """A task agent's API: what each route answers is set on the instance."""

    def __init__(self) -> None:
        self.tasks: list[Any] = [task_dict(2), task_dict(1, status="running")]
        self.next_cursor: Any = None
        self.items: list[Any] = [
            {"index": 0, "status": "succeeded", "input": "a", "result": {"ok": 1},
             "error": None, "usage": {"cost_usd": 0.1, "tool_calls": 2}},
        ]  # fmt: skip
        self.events = sse([(1, "status", '{"status":"running"}'), (2, "note", '{"text":"hi"}')])
        self.seen: list[Request] = []
        app = FastAPI()

        @app.get("/health")
        async def health() -> dict[str, str]:
            return {"status": "ok"}

        @app.get("/v1/tasks")
        async def tasks(request: Request) -> Any:
            self.seen.append(request)
            return {"tasks": self.tasks, "next_cursor": self.next_cursor}

        @app.get("/v1/tasks/{task_id}")
        async def one(task_id: str, request: Request) -> Any:
            self.seen.append(request)
            for t in self.tasks:
                if isinstance(t, dict) and t.get("id") == task_id:
                    return t
            return PlainTextResponse("no", status_code=404)

        @app.get("/v1/tasks/{task_id}/items")
        async def items(task_id: str, request: Request) -> Any:
            self.seen.append(request)
            return {"items": self.items, "next_cursor": "100" if len(self.items) > 100 else None}

        @app.get("/v1/tasks/{task_id}/events")
        async def events(task_id: str, request: Request) -> Any:
            self.seen.append(request)
            return PlainTextResponse(self.events, media_type="text/event-stream")

        self.app = app


@pytest.fixture
def task_agent(fake_target) -> TaskAgent:
    agent = TaskAgent()
    fake_target.app_factory = lambda env: agent.app
    return agent


async def deployed_task_agent(app) -> tuple[httpx.AsyncClient, str, dict[str, str]]:
    """A task agent deployed as a container before plan 2 (not moved yet): its tasks are
    read from the container."""
    from test_runtime_preview import _ready_task_project

    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    with task_containers():
        r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200 and shown["status"] == "running", shown
    return c, pid, app.state.target.containers[NAME].env


async def test_tasks_from_the_deployed_agent(app, task_agent):
    c, pid, env = await deployed_task_agent(app)
    task_agent.next_cursor = "7"
    r = await c.get(f"/api/projects/{pid}/tasks", params={"status": "running", "cursor": "9"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "deployed" and body["error"] is None and body["nextCursor"] == "7"
    assert [t["id"] for t in body["tasks"]] == ["task_2", "task_1"]
    t = body["tasks"][0]
    assert set(t) == TASK_FIELDS
    assert t["usage"] == {
        "tokensIn": 10, "tokensOut": 20, "costUsd": 0.25, "toolCalls": 7, "runningS": 299.0
    }  # fmt: skip
    assert t["limits"] == {"timeMinutes": 30, "toolCalls": 150, "costUsd": 2.0}
    assert t["progress"] == {
        "itemsDone": 3, "itemsTotal": 3, "planDone": 0, "planTotal": 0, "lastNote": "All done"
    }  # fmt: skip
    assert t["result"] == '{"items": 3}' and t["truncated"] is False
    sent = task_agent.seen[-1]
    assert dict(sent.query_params) == {"status": "running", "cursor": "9", "limit": "20"}
    assert sent.headers["authorization"] == f"Bearer {env['AGENT_API_KEY']}"
    for secret in (env["AGENT_API_KEY"], env["MODEL_API_KEY"], env["WEBHOOK_SECRET"]):
        assert secret not in r.text

    one = await c.get(f"/api/projects/{pid}/tasks/task_1")
    assert one.status_code == 200, one.text
    detail = one.json()
    assert set(detail) == TASK_FIELDS | {"items", "itemsNextCursor", "events", "moreEvents"}
    assert detail["id"] == "task_1" and detail["status"] == "running"
    assert detail["items"] == [
        {"index": 0, "status": "succeeded", "input": "a", "result": '{"ok": 1}', "error": None,
         "usage": {"tokensIn": None, "tokensOut": None, "costUsd": 0.1, "toolCalls": 2,
                   "runningS": None},
         "truncated": False},
    ]  # fmt: skip
    assert detail["events"] == [
        {"seq": 1, "type": "status", "data": {"status": "running"}, "truncated": False},
        {"seq": 2, "type": "note", "data": {"text": "hi"}, "truncated": False},
    ]
    assert detail["moreEvents"] is False and detail["itemsNextCursor"] is None
    assert [s.url.path for s in task_agent.seen[-3:]] == [
        "/v1/tasks/task_1",
        "/v1/tasks/task_1/items",
        "/v1/tasks/task_1/events",
    ]
    assert task_agent.seen[-2].query_params["limit"] == "100"
    missing = await c.get(f"/api/projects/{pid}/tasks/task_nope")
    assert missing.status_code == 404 and missing.json() == {"detail": "No task with that id."}
    await c.aclose()


async def test_tasks_from_a_test_session(app, task_agent):
    """A test session in a container (the path kept until plan 3); inside Zerolag:
    `tests/agents/task/test_preview.py::test_activity_reads_a_native_test_session`."""
    from test_runtime_preview import task_preview_containers

    with task_preview_containers():
        await _tasks_from_a_test_session(app)


async def _tasks_from_a_test_session(app):
    from test_runtime_preview import _ready_task_project

    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/tasks")).status_code in (404, 405)
    empty = (await c.get(f"/api/projects/{pid}/tasks")).json()
    assert empty == {"source": None, "tasks": [], "nextCursor": None, "error": None}
    assert (await c.get(f"/api/projects/{pid}/tasks/task_1")).status_code == 409
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    body = (await c.get(f"/api/projects/{pid}/tasks")).json()
    assert body["source"] == "test" and [t["id"] for t in body["tasks"]] == ["task_2", "task_1"]
    one = await c.get(f"/api/projects/{pid}/tasks/task_2")
    assert one.status_code == 200 and len(one.json()["events"]) == 2
    key = app.state.preview_keys[(pid, owner)]
    assert key not in one.text and key not in json.dumps(body)
    await c.aclose()


async def test_tasks_are_cleaned_and_capped(app, task_agent):
    c, pid, _ = await deployed_task_agent(app)
    big = "r" * (70 * 1024)
    task_agent.tasks = [
        task_dict(1, result=big, error="e" * (5 * 1024)),
        {"id": None},  # no usable id: dropped
        "not a task",
        {"id": "x" * 201},
        task_dict(
            2,
            status="exploded",
            shape="weird",
            created_at=123,
            usage={"tokens_in": -1, "cost_usd": float("inf"), "tool_calls": True},
            limits="nope",
            progress={"items_done": "3", "last_note": "n" * (5 * 1024)},
        ),
        *[task_dict(i) for i in range(3, 40)],
    ]
    task_agent.next_cursor = "not-a-cursor"
    body = (await c.get(f"/api/projects/{pid}/tasks", params={"limit": 5})).json()
    assert [t["id"] for t in body["tasks"]] == ["task_1", "task_2"]  # 5 raw, 3 dropped
    assert body["nextCursor"] is None
    first, odd = body["tasks"]
    assert len(first["result"].encode()) == 4 * 1024 and len(first["error"]) == 4 * 1024
    assert first["truncated"] is True
    assert (odd["status"], odd["shape"], odd["createdAt"]) == (None, None, None)
    assert odd["usage"]["tokensIn"] is None and odd["usage"]["costUsd"] is None
    assert odd["usage"]["toolCalls"] is None
    assert odd["limits"] == {"timeMinutes": None, "toolCalls": None, "costUsd": None}
    assert odd["progress"]["itemsDone"] is None
    assert len(odd["progress"]["lastNote"]) == 4 * 1024 and odd["truncated"] is True

    task_agent.items = [
        {"index": i, "status": "succeeded", "input": "i" * 5000} for i in range(150)
    ]
    task_agent.items.insert(0, {"index": "zero"})  # no usable index: dropped
    events = [(i, "note", json.dumps({"n": i})) for i in range(1, 601)]
    events[0] = (1, "note", json.dumps({"text": "t" * 5000}))  # over 4 KB: data dropped
    events[1] = (2, "x" * 17, "{}")  # an odd type: dropped
    events[2] = (3, "note", "not json")
    task_agent.events = sse(events)
    detail = (await c.get(f"/api/projects/{pid}/tasks/task_1")).json()
    assert detail["result"] == big[: 64 * 1024] and detail["truncated"] is True  # 64 KB here
    assert len(detail["items"]) == 99 and detail["itemsNextCursor"] == "100"
    assert len(detail["items"][0]["input"]) == 4 * 1024 and detail["items"][0]["truncated"]
    assert len(detail["events"]) == 500 and detail["moreEvents"] is True
    assert detail["events"][0] == {"seq": 1, "type": "note", "data": None, "truncated": True}
    assert detail["events"][1] == {"seq": 3, "type": "note", "data": None, "truncated": True}
    assert detail["events"][2]["data"] == {"n": 4}
    await c.aclose()


async def test_a_running_tasks_events_stop_when_caught_up(app, task_agent):
    c, pid, _ = await deployed_task_agent(app)
    task_agent.events = sse([(1, "status", '{"status":"running"}')], keepalive=True) + sse(
        [(2, "note", "{}")]
    )
    detail = (await c.get(f"/api/projects/{pid}/tasks/task_1")).json()
    assert [e["seq"] for e in detail["events"]] == [1]
    assert detail["moreEvents"] is True
    await c.aclose()


async def test_an_agent_that_echoes_its_key_in_tasks_is_withheld(app, task_agent):
    c, pid, env = await deployed_task_agent(app)
    task_agent.tasks = [task_dict(1, result=f"my key is {env['AGENT_API_KEY']}")]
    r = await c.get(f"/api/projects/{pid}/tasks")
    assert r.json() == {
        "source": "deployed",
        "tasks": [],
        "nextCursor": None,
        "error": "The agent's run history couldn't be read.",
    }
    assert env["AGENT_API_KEY"] not in r.text
    one = await c.get(f"/api/projects/{pid}/tasks/task_1")
    assert one.status_code == 502 and env["AGENT_API_KEY"] not in one.text
    task_agent.tasks = [task_dict(1)]
    task_agent.events = sse([(1, "note", json.dumps({"text": env["WEBHOOK_SECRET"]}))])
    one = await c.get(f"/api/projects/{pid}/tasks/task_1")
    assert one.status_code == 502 and env["WEBHOOK_SECRET"] not in one.text
    await c.aclose()


@pytest.mark.parametrize(
    "query",
    [{"status": "bogus"}, {"cursor": "abc"}, {"limit": 0}, {"limit": 101}],
)
async def test_bad_task_queries_are_422(app, task_agent, query):
    c, pid, _ = await deployed_task_agent(app)
    assert (await c.get(f"/api/projects/{pid}/tasks", params=query)).status_code == 422
    assert (await c.get(f"/api/projects/{pid}/tasks/a.b")).status_code in (404, 422)
    await c.aclose()


async def test_another_user_gets_404_for_tasks(app, task_agent):
    c, pid, _ = await deployed_task_agent(app)
    other, _ = await login(app)
    assert (await other.get(f"/api/projects/{pid}/tasks")).status_code == 404
    assert (await other.get(f"/api/projects/{pid}/tasks/task_1")).status_code == 404
    await other.aclose()
    await c.aclose()


async def test_an_event_stream_that_never_answers_is_cut(app, task_agent, monkeypatch):
    import asyncio

    monkeypatch.setattr(activity, "EVENTS_TOTAL_S", 0.3)
    c, pid, _ = await deployed_task_agent(app)

    @task_agent.app.get("/v1/tasks/{task_id}/events", include_in_schema=False)
    async def hang(task_id: str) -> Any:
        await asyncio.sleep(30)

    task_agent.app.router.routes.insert(0, task_agent.app.router.routes.pop())
    r = await c.get(f"/api/projects/{pid}/tasks/task_1")
    assert r.status_code == 200, r.text
    assert r.json()["events"] == [] and r.json()["moreEvents"] is True
    await c.aclose()


async def test_events_in_tiny_chunks_are_parsed_in_linear_time(app, task_agent, monkeypatch):
    """A stream that trickles in (here ~4 MB in 512-byte chunks) is scanned only where it is
    new: re-parsing the whole buffer on every chunk would take minutes."""
    import time
    from collections.abc import AsyncIterator

    c, pid, _ = await deployed_task_agent(app)
    blob = json.dumps({"text": "t" * 10_000})  # over 4 KB: its data is dropped
    body = sse([(i, "note", blob) for i in range(1, 401)]).encode()
    assert len(body) > 4_000_000

    class Tiny(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for i in range(0, len(body), 512):
                yield body[i : i + 512]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Tiny())
        return (
            httpx.Response(200, json={"items": [], "next_cursor": None})
            if request.url.path.endswith("/items")
            else httpx.Response(200, json=task_dict(1))
        )

    real = app.state.agent_http
    app.state.agent_http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(activity, "EVENTS_TOTAL_S", 60.0)
    try:
        started = time.monotonic()
        r = await c.get(f"/api/projects/{pid}/tasks/task_1")
        took = time.monotonic() - started
    finally:
        await app.state.agent_http.aclose()
        app.state.agent_http = real
    assert r.status_code == 200, r.text
    events = r.json()["events"]
    assert [e["seq"] for e in events] == list(range(1, 401))
    assert all(e["truncated"] and e["data"] is None for e in events)
    assert r.json()["moreEvents"] is False
    assert took < 5.0, took


def test_the_scan_looks_only_at_new_bytes():
    scan = activity._Scan()
    raw = bytearray()
    for piece in (b"id: 1\nevent: note\nda", b"ta: {}\n", b"\nid: 2\n", b"event: x\ndata: 1\n\n"):
        raw += piece
        scan.feed(raw, len(piece))
    assert (scan.events, scan.caught_up, scan.done) == (2, False, len(raw))
    raw += b": keep-alive\n\nid: 3\nevent: y\n\n"
    scan.feed(raw, 32)
    assert scan.caught_up and scan.events == 2


async def test_activity_reads_every_users_runs(app, upstream_mock, agents, monkeypatch):  # noqa: F811
    seen: list[tuple[str, dict | None]] = []
    real = activity.agents.get_agent

    async def spy(app_, name, key, path, params=None, **kw):
        seen.append((path, params))
        return await real(app_, name, key, path, params, **kw)

    monkeypatch.setattr(activity.agents, "get_agent", spy)
    c, _, pid, out = await deployed(app, upstream_mock)
    run = await rest_run(app, out["apiKey"], "I want my money back")
    assert (await c.get(f"/api/projects/{pid}/runs")).status_code == 200
    assert (await c.get(f"/api/projects/{pid}/runs/{run['run_id']}")).status_code == 200
    assert [(p, (q or {}).get("allUsers")) for p, q in seen] == [
        ("/v1/runs", "true"),
        (f"/v1/runs/{run['run_id']}", "true"),
    ]
    await c.aclose()
