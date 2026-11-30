"""Kill the agent (`kill -9`) at each point of a task's life, start it again, and check it
finished as an uninterrupted run did, with no finished step run twice (spec §6.13).

The kill moment comes from the fake services' logs (a held model call, tool call or
webhook request), or from the task's own progress, never from a fixed sleep. Each test
runs on SQLite, and on Postgres when ZEROLAG_TEST_POSTGRES_URL is set.
"""

import asyncio
import importlib.util
import os
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
POSTGRES_URL = os.environ.get("ZEROLAG_TEST_POSTGRES_URL")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


S = _load("task_durability_scenarios_kill", HERE / "scenarios.py")
_d = _load("task_test_durable_for_kill", HERE.parent / "test_durable.py")  # _clean_postgres

pytestmark = pytest.mark.durability

DBS = pytest.mark.parametrize(
    "db",
    [
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(not POSTGRES_URL, reason="ZEROLAG_TEST_POSTGRES_URL not set"),
        ),
    ],
)


@pytest.fixture
def database_url(db):
    """'' (SQLite in the package) or the test Postgres, emptied before and after."""
    if db == "sqlite":
        yield ""
        return
    asyncio.run(_d._clean_postgres(POSTGRES_URL))
    try:
        yield POSTGRES_URL
    finally:
        asyncio.run(_d._clean_postgres(POSTGRES_URL))


@pytest.fixture(scope="module")
def uninterrupted(tmp_path_factory):
    """Each scenario's outcome when nothing is killed (run once per module, on demand)."""
    seen = {}

    def get(scenario):
        if scenario.name not in seen:
            dest = tmp_path_factory.mktemp(f"uninterrupted_{scenario.name}")
            seen[scenario.name] = S.run_uninterrupted(dest, scenario)
        return seen[scenario.name]

    return get


POINTS = {
    # point: (scenario, what to hold)
    "mid_model_step": (S.RESEARCH, {"hold_model": "2"}),
    "mid_tool_step": (S.RESEARCH, {"hold_tool": "R1"}),
    "between_items": (S.BATCH, {}),
    "during_finalise": (S.FINALISE, {"hold_model": "finalise"}),
    "during_webhook_delivery": (S.WEBHOOK, {"hold_hook": True}),
}


@DBS
@pytest.mark.parametrize("point", list(POINTS))
def test_kill_points(tmp_path, db, database_url, point, uninterrupted):
    scenario, hold = POINTS[point]
    expected = uninterrupted(scenario)
    services = S.Services(scenario.script, **hold)
    with (
        S.served(services) as url,
        S.agent_for(tmp_path / "pkg", url, scenario, database_url=database_url) as agent,
    ):
        agent.start()
        task_id = S.create(agent, scenario)
        if point == "between_items":
            # two items done, the rest not: kill there

            def two_done():
                done = [i["index"] for i in S.items(agent, task_id) if i["status"] == "succeeded"]
                return done if len(done) >= 2 else None

            done = S.wait_until(two_done, what="two items to finish")
        else:
            services.wait_held()
        model_before, tools_before = list(services.model_log), list(services.tool_log)
        agent.kill_9()
        services.release()
        agent.restart()
        got = S.outcome(agent, task_id, scenario)
        if point == "during_webhook_delivery":
            S.wait_until(services.twoxx, what="a 2xx delivery")
            deliveries = agent.request("GET", f"/_test/tasks/{task_id}").json()["deliveries"]

    assert got == expected
    if point == "between_items":
        finished_items = {S.ITEMS[i] for i in done}
        finished_model = {f"{x}:{n}" for x in finished_items for n in (0, 1)}
        finished_tools = {f"B-{x}" for x in finished_items}
    else:
        held = hold.get("hold_model") or hold.get("hold_tool")
        finished_model = set(model_before) - {held}
        finished_tools = set(tools_before) - {held}
    model = S.check_counts(
        services.model_log, set(scenario.script) - _unused(scenario), finished_model, label="model"
    )
    tools = S.check_counts(services.tool_log, _queries(scenario), finished_tools, label="tools")
    if hold.get("hold_model"):  # the kill cut that call off: its step ran again
        assert model[hold["hold_model"]] == 2, model
    if hold.get("hold_tool"):
        assert tools[hold["hold_tool"]] == 2, tools
    if point == "during_webhook_delivery":
        # the held attempt never answered; the attempt run again got the only 2xx
        assert [e["status"] for e in services.hook_log] == [503, 200]
        assert len(services.twoxx()) == 1, services.hook_log
        assert {e["id"] for e in services.hook_log} == {f"{task_id}:succeeded"}
        assert [d["status_code"] for d in deliveries][-1] == 200
        assert {d["webhook_id"] for d in deliveries} == {f"{task_id}:succeeded"}


def _queries(scenario):
    """The tool steps an uninterrupted run makes (each searches its own name)."""
    used = set(scenario.script) - _unused(scenario)
    return {
        b["input"]["query"]
        for key in used
        if isinstance(scenario.script[key], dict)
        for b in scenario.script[key].get("content", [])
        if b.get("name") == "web_search"
    }


def _unused(scenario):
    """Scripted turns a run never reaches (the limit stops FINALISE before turn 2)."""
    return {"2"} if scenario is S.FINALISE else set()


@DBS
def test_cancel_race(tmp_path, db, database_url):
    """Cancel while a tool step is in flight: the task ends `cancelled` and no step after
    it starts (no model or tool call)."""
    scenario = S.CANCEL
    services = S.Services(scenario.script, hold_tool="C1")
    with (
        S.served(services) as url,
        S.agent_for(tmp_path / "pkg", url, scenario, database_url=database_url) as agent,
    ):
        agent.start()
        task_id = S.create(agent, scenario)
        services.wait_held()
        r = agent.request("POST", f"/v1/tasks/{task_id}/cancel")
        assert r.status_code == 200 and r.json()["status"] == "cancelled"
        services.release()  # the in-flight tool call answers now: too late to matter
        task = S.wait_end(agent, task_id)
        # long enough for a step to have started: the queue polls every 0.5 s
        time.sleep(1.5)
        after = agent.request("GET", f"/_test/tasks/{task_id}").json()
    assert task["status"] == "cancelled" and after["status"] == "cancelled"
    assert services.model_log == ["0", "1"]
    assert services.tool_log == ["C0", "C1"]
    tool_events = [e["data"]["name"] for e in after["events"] if e["type"] == "tool_call"]
    assert len(tool_events) <= 2
    # the in-flight call's own `tool_call` event may land after the final status: the
    # call did happen (the SSE stream has closed by then)
    ends = [e["data"] for e in after["events"] if e["type"] == "status"]
    messages = _load("task_messages_cancel", agent.package / "app" / "messages.py")
    assert ends[-1] == {"status": "cancelled", "error": messages.CANCELLED}


@DBS
def test_webhook_receiver_down_then_up(tmp_path, db, database_url):
    """The receiver refuses twice, then accepts: one 2xx, one webhook-id throughout."""
    scenario = S.WEBHOOK
    services = S.Services(scenario.script, hook_statuses=(503, 503, 200))
    env = {"ZL_TEST_BACKOFF_S": "0.2"}
    with (
        S.served(services) as url,
        S.agent_for(tmp_path / "pkg", url, scenario, database_url=database_url, env=env) as agent,
    ):
        agent.start()
        task_id = S.create(agent, scenario)
        assert S.wait_end(agent, task_id)["status"] == "succeeded"
        S.wait_until(services.twoxx, what="a 2xx delivery")

        def recorded():
            rows = agent.request("GET", f"/_test/tasks/{task_id}").json()["deliveries"]
            return rows if len(rows) == 3 else None

        rows = S.wait_until(recorded, what="three recorded attempts")
    assert [e["status"] for e in services.hook_log] == [503, 503, 200]
    assert {e["id"] for e in services.hook_log} == {f"{task_id}:succeeded"}
    assert [(r["attempt"], r["status_code"]) for r in rows] == [(1, 503), (2, 503), (3, 200)]
    assert {r["webhook_id"] for r in rows} == {f"{task_id}:succeeded"}
