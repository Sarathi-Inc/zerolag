"""The research shape, end to end in-process: the real app's lifespan launches DBOS, a fake
model answers the Messages calls and a fake tool gateway the tool calls."""

import asyncio
import copy
import importlib
import importlib.util
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml

HERE = Path(__file__).resolve().parent
POSTGRES_URL = os.environ.get("ZEROLAG_TEST_POSTGRES_URL")


def _conftest():
    spec = importlib.util.spec_from_file_location(
        "templates_conftest_research", HERE.parents[1] / "conftest.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_c = _conftest()
FakeModel, FakeGateway, tool_use, wants = _c.FakeModel, _c.FakeGateway, _c.tool_use, _c.wants
TERMINAL = ("succeeded", "failed", "cancelled", "stopped", "interrupted")
CAP = (
    "Deployed agents have used their share of today's limit ($12.00). "
    "It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
)


class Agent:
    def __init__(self, app, model, gateway, pkg):
        self.app, self.model, self.gateway, self.pkg = app, model, gateway, pkg
        self.store = app.state.store
        self.durable = app.state.durable
        self.settings = app.state.settings
        self.messages = importlib.import_module(f"{pkg}.messages")

    async def start(self, input="Compare three shops' refund policies.", limits=None, tools=None):
        limits = self.settings.task.limits.lowered(limits)
        snapshot = self.settings.plan_snapshot(limits)
        if tools is not None:
            snapshot["tools"] = tools
        task, _ = await self.store.create(
            input=input,
            items=None,
            instruction=None,
            limits={},
            webhook_url=None,
            idempotency_key=None,
            plan_snapshot=snapshot,
        )
        await self.durable.start(task.id, "research_task")
        return task.id

    async def finished(self, task_id, timeout=20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = await self.store.get(task_id)
            # the final `status` event is written just after the status itself
            if task.status in TERMINAL and await self.store.event_seq(task_id, "status:end"):
                return task
            await asyncio.sleep(0.05)
        raise AssertionError("the task didn't finish")

    async def events(self, task_id):
        return await self.store.events_after(task_id, 0)

    def offered(self, request_index):
        return [t["name"] for t in self.model.requests[request_index]["body"].get("tools", [])]


@asynccontextmanager
async def agent(
    tmp_path: Path,
    replies,
    *,
    tools=None,
    gateway=None,
    standalone=False,
    spec_changes=None,
    before_start=None,
    db="sqlite",
    skills=None,
    **settings_kw,
):
    tools = copy.deepcopy(_c.TOOLS if tools is None else tools)
    package = _c.render(
        "task",
        copy.deepcopy(_c.TASK_PRD),
        {"prompt.md": _c.PROMPT},
        tmp_path / "pkg",
        tools=tools,
        skills=skills,
    )
    main = _c.import_main(package)
    pkg = main.__name__.rpartition(".")[0]
    if before_start:
        before_start(pkg)
    spec = yaml.safe_load((package / "agent.yaml").read_text())
    for key, value in (spec_changes or {}).items():
        spec[key] = value if not isinstance(value, dict) else {**spec.get(key, {}), **value}
    fake = FakeModel(replies=list(replies))
    gw = gateway or FakeGateway()
    extra: dict[str, Any] = {} if standalone else {"zerolag_tools_url": _c.TOOLS_URL}
    extra.update(settings_kw)
    if db == "postgres":
        extra["database_url"] = await _fresh_postgres()
    settings = main.Settings(
        agent_api_key="k",
        model_api_key="mk",
        model_base_url="http://gateway.test/gateway",
        root=package,
        spec=spec,
        **extra,
    )
    model_http = httpx2.AsyncClient(transport=httpx2.MockTransport(fake.handler))
    tools_http = httpx2.AsyncClient(transport=httpx2.MockTransport(gw.handler))
    app = main.create_app(settings, http_client=model_http, tools_http=tools_http)
    async with model_http, tools_http, app.router.lifespan_context(app):
        yield Agent(app, fake, gw, pkg)


async def _fresh_postgres() -> str:
    """Drop DBOS's schema and the task tables, so the test starts empty."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    assert POSTGRES_URL
    engine = create_async_engine(POSTGRES_URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS dbos CASCADE"))
        for table in (
            "webhook_deliveries",
            "task_notes",
            "task_turns",
            "task_items",
            "task_events",
            "tasks",
        ):
            await conn.execute(text(f"DROP TABLE IF EXISTS {table} CASCADE"))
    await engine.dispose()
    return POSTGRES_URL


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


def finish(report="# Report\n\nShop 0 is fairest.\n\n## Sources\n\n- https://shop0.example"):
    return wants(tool_use("finish", {"report": report}))


def note(text="Shop 0 refunds within 30 days.", sources=("https://shop0.example",)):
    return wants(tool_use("write_note", {"text": text, "sources": list(sources)}))


def search(*queries, cost=None):
    reply = wants(*[tool_use("web_search", {"query": q}) for q in queries])
    if cost is not None:
        reply["headers"] = {"x-zerolag-cost-usd": str(cost)}
    return reply


@DBS
async def test_research_happy_path(tmp_path, db):
    plan = wants(
        tool_use(
            "update_plan",
            {
                "items": [
                    {"text": "Search for policies", "status": "doing"},
                    {"text": "Write the report", "status": "todo"},
                ]
            },
        )
    )
    report = "# Report\n\nShop 0 is fairest.\n\n## Sources\n\n- https://shop0.example"
    replies = [plan, search("shop 0", "shop 1"), note(), finish(report)]
    async with agent(tmp_path, replies, db=db) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "succeeded", task.error
        assert task.result == report
        assert task.tool_calls == 2  # internal tools aren't counted
        assert a.gateway.names() == ["web_search", "web_search"]
        assert a.gateway.requests[0]["headers"]["x-zerolag-run-id"] == task_id
        types = [e.type for e in await a.events(task_id)]
        assert types.count("tool_call") == 2
        assert types.count("plan") == 1 and types.count("note") == 1
        events = await a.events(task_id)
        assert events[-1].type == "status" and events[-1].data["status"] == "succeeded"
        assert [e.seq for e in events] == list(range(1, len(events) + 1))
        assert await a.store.plan(task_id) == [
            {"text": "Search for policies", "status": "doing"},
            {"text": "Write the report", "status": "todo"},
        ]
        assert [n.text for n in await a.store.notes(task_id)] == ["Shop 0 refunds within 30 days."]
        assert set(a.offered(0)) == {
            "web_search",
            "read_page",
            "update_plan",
            "write_note",
            "finish",
        }
        # the 4th turn sees the plan, the note (untrusted) and the earlier tool exchanges
        last = a.model.requests[3]["body"]
        first_text = last["messages"][0]["content"][0]["text"]
        assert "Search for policies" in first_text and "Shop 0 refunds" in first_text
        assert [m["role"] for m in last["messages"]][:3] == ["user", "assistant", "user"]
        assert a.messages.UNKNOWN_OUTCOME not in json.dumps(last)


async def test_stops_at_tool_call_limit(tmp_path):
    replies = [search("a", "b"), search("c", "d"), "Partial report from notes."]
    async with agent(tmp_path, replies) as a:
        task_id = await a.start(limits={"tool_calls": 3})
        task = await a.finished(task_id)
        assert task.status == "stopped"
        assert task.error == a.messages.STOPPED_CALLS.format(n=3)
        assert task.result == "Partial report from notes."
        assert len(a.gateway.requests) == 3  # the 4th call is never made
        assert len(a.model.requests) == 3
        assert "tools" not in a.model.requests[2]["body"]  # finalise: no tools
        types = [e.type for e in await a.events(task_id)]
        assert "limit" in types and types[-1] == "status"


async def test_stops_at_cost_limit(tmp_path):
    replies = [search("a", cost=0.6), search("b", cost=0.6), "Partial.", search("c")]
    async with agent(tmp_path, replies) as a:
        task_id = await a.start(limits={"cost_usd": 1.0})
        task = await a.finished(task_id)
        assert task.status == "stopped"
        assert task.error == a.messages.STOPPED_COST.format(usd=1.0)
        assert task.result == "Partial."
        assert len(a.model.requests) == 3  # two turns and the finalise call; no 3rd turn
        assert "tools" not in a.model.requests[2]["body"]
        assert len(a.gateway.requests) == 1  # checked before the 2nd turn's tool call too
        assert task.cost_usd == pytest.approx(1.2)


async def test_model_error_fails_keeping_notes(tmp_path):
    async with agent(tmp_path, [note(), (400, "The request was invalid.")]) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "failed"
        assert task.error == "The model call failed (400): The request was invalid."
        assert [n.text for n in await a.store.notes(task_id)] == ["Shop 0 refunds within 30 days."]
        assert "Shop 0 refunds within 30 days." in task.result
        assert len(a.model.requests) == 2


@DBS
async def test_daily_cap_stops_with_partial(tmp_path, db):
    replies = [note(), (429, CAP, {"x-should-retry": "false"}), "never asked"]
    async with agent(tmp_path, replies, db=db) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "stopped"
        assert task.error == CAP
        assert "Shop 0 refunds within 30 days." in task.result
        assert "https://shop0.example" in task.result
        assert len(a.model.requests) == 2  # no retry and no finalise call


async def test_resumed_task_tools_narrowed(tmp_path):
    replies = [wants(tool_use("read_page", {"url": "https://shop0.example"})), finish()]
    async with agent(tmp_path, replies, tools=_c.TOOLS[:1]) as a:
        task_id = await a.start(tools=["web_search", "read_page"])
        task = await a.finished(task_id)
        assert task.status == "succeeded"
        assert set(a.offered(0)) == {"web_search", "update_plan", "write_note", "finish"}
        assert a.gateway.requests == []  # read_page isn't offered, so it isn't called
        result = a.model.requests[1]["body"]["messages"][-1]["content"][0]
        assert result["is_error"] is True and "read_page" in result["content"]


async def test_tools_added_since_the_snapshot_are_not_offered(tmp_path):
    async with agent(tmp_path, [finish()]) as a:
        task_id = await a.start(tools=["web_search"])
        assert (await a.finished(task_id)).status == "succeeded"
        assert "read_page" not in a.offered(0)


async def test_empty_reply_retried_then_fails(tmp_path):
    empty = {"content": [], "stop_reason": "max_tokens"}
    async with agent(tmp_path, [note(), empty, empty, "never asked"]) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "failed"
        assert task.error == "The model returned no text (stop reason: max_tokens)."
        assert len(a.model.requests) == 3  # the empty turn was tried once more, then no more
        assert len(await a.store.notes(task_id)) == 1


async def test_empty_reply_retried_once_then_carries_on(tmp_path):
    empty = {"content": [], "stop_reason": "max_tokens"}
    async with agent(tmp_path, [empty, finish("Done.")]) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "succeeded" and task.result == "Done."


async def test_text_reply_finishes_a_text_task(tmp_path):
    async with agent(tmp_path, ["Here is the report."]) as a:
        task = await a.finished(await a.start())
        assert task.status == "succeeded" and task.result == "Here is the report."


async def test_json_finish_is_validated(tmp_path):
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
    }
    replies = [
        wants(tool_use("finish", {"result": {"wrong": 1}})),
        wants(tool_use("finish", {"result": {"answer": "Shop 0"}})),
    ]
    changes = {"task": {"output": "json"}, "output": {"format": "json", "schema": schema}}
    async with agent(tmp_path, replies, spec_changes=changes) as a:
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert task.result == {"answer": "Shop 0"}
        finish_spec = next(t for t in a.model.requests[0]["body"]["tools"] if t["name"] == "finish")
        assert finish_spec["input_schema"]["properties"]["result"] == schema
        refused = a.model.requests[1]["body"]["messages"][-1]["content"][0]
        assert refused["is_error"] is True


async def test_cancel_stops_without_finalising(tmp_path):
    slow = {**search("a"), "delay": 0.6}
    async with agent(tmp_path, [slow, "never asked"]) as a:
        task_id = await a.start()
        while not a.model.requests:
            await asyncio.sleep(0.02)
        await a.store.set_status(task_id, "cancelled", error=a.messages.CANCELLED)
        await asyncio.sleep(1.5)
        assert len(a.model.requests) == 1
        assert a.gateway.requests == []
        task = await a.store.get(task_id)
        assert task.status == "cancelled" and task.result is None


def _send_tool(pkg, calls):
    """A test-only tool that isn't safe to repeat, registered in the package's registry."""
    registry = importlib.import_module(f"{pkg}.zltools.registry")

    async def run(data, ctx):
        calls.append(data)
        return registry.ToolResult(ok=True, result={"sent": True})

    registry.register(
        registry.ToolDef(
            "send_message",
            "Send a message.",
            SEND_SPEC["input_schema"],
            run,
            repeatable=False,
        )
    )


SEND_SPEC = {
    "name": "send_message",
    "description": "Send a message.",
    "input_schema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    },
}


@DBS
async def test_unknown_outcome_guard(tmp_path, db):
    calls: list = []
    replies = [wants(tool_use("send_message", {"text": "hi"})), finish("Done.")]
    async with agent(
        tmp_path,
        replies,
        tools=[SEND_SPEC],
        standalone=True,
        before_start=lambda pkg: _send_tool(pkg, calls),
        db=db,
    ) as a:
        original = a.durable.start

        async def start_after_marker(task_id, workflow):
            # as if a first run of the step had started the tool and then crashed
            await a.store.append_event(
                task_id, "marker", {"name": "send_message"}, key="started:turn0:tool0"
            )
            return await original(task_id, workflow)

        a.durable.start = start_after_marker
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert calls == []  # never called
        result = a.model.requests[1]["body"]["messages"][-1]["content"][0]
        assert result["is_error"] is True
        assert a.messages.UNKNOWN_OUTCOME in result["content"]
        done = [e for e in await a.events(task.id) if e.key == "turn0:tool0"]
        assert done[0].data["error"] == a.messages.UNKNOWN_OUTCOME


async def test_non_repeatable_tool_records_a_marker_before_running(tmp_path):
    calls: list = []
    replies = [wants(tool_use("send_message", {"text": "hi"})), finish("Done.")]
    async with agent(
        tmp_path,
        replies,
        tools=[SEND_SPEC],
        standalone=True,
        before_start=lambda pkg: _send_tool(pkg, calls),
    ) as a:
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert calls == [{"text": "hi"}]
        events = await a.events(task.id)
        keys = [e.key for e in events]
        assert keys.index("started:turn0:tool0") < keys.index("turn0:tool0")
        marker = events[keys.index("started:turn0:tool0")]
        assert marker.type == "marker"  # not a tool_call: the event stream leaves it out
        assert [e.type for e in events].count("tool_call") == 1


async def test_repeatable_tools_write_no_marker(tmp_path):
    async with agent(tmp_path, [search("a"), finish()]) as a:
        task = await a.finished(await a.start())
        keys = [e.key or "" for e in await a.events(task.id)]
        assert not any(k.startswith("started:") for k in keys)


def test_model_is_built_without_sdk_retries(tmp_path):
    package = _c.render(
        "task", copy.deepcopy(_c.TASK_PRD), {"prompt.md": _c.PROMPT}, tmp_path / "p"
    )
    main = _c.import_main(package)
    app = main.create_app(main.Settings(agent_api_key="k", model_api_key="k", root=package))
    assert app.state.durable.model._client.max_retries == 0


def _before(a, prepare):
    """Run `prepare(task_id)` after the task is created and before it starts: as if an
    earlier run of its steps had got that far and then crashed."""
    original = a.durable.start

    async def start(task_id, workflow):
        await prepare(task_id)
        return await original(task_id, workflow)

    a.durable.start = start


async def test_rerun_turn_reuses_the_saved_reply(tmp_path):
    async with agent(tmp_path, ["never asked"]) as a:
        block = tool_use("finish", {"report": "From the first run."})

        async def saved(task_id):
            content = {"kind": "model", "content": [block], "stop": "tool_use"}
            await a.store.save_turn(task_id, "turn0", content)

        _before(a, saved)
        task = await a.finished(await a.start())
        assert task.status == "succeeded" and task.result == "From the first run."
        assert a.model.requests == []  # not billed twice


async def test_rerun_tool_step_after_its_event_does_not_call_again(tmp_path):
    async with agent(tmp_path, [finish("Done.")]) as a:
        block = tool_use("web_search", {"query": "x"})

        async def done(task_id):
            await a.store.save_turn(
                task_id, "turn0", {"kind": "model", "content": [block], "stop": "tool_use"}
            )
            await a.store.save_turn(
                task_id,
                "turn0:tool0",
                {"kind": "tool", "tool_use": block, "ok": True, "content": "{}"},
            )
            await a.store.append_event(
                task_id, "tool_call", {"name": "web_search", "ok": True}, key="turn0:tool0"
            )

        _before(a, done)
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert a.gateway.requests == []
        assert [e.type for e in await a.events(task.id)].count("tool_call") == 1


async def test_finish_in_the_turn_that_reaches_a_limit_is_kept(tmp_path):
    reply = wants(
        tool_use("web_search", {"query": "a"}),
        tool_use("web_search", {"query": "b"}),
        tool_use("finish", {"report": "Found it."}),
    )
    async with agent(tmp_path, [reply, "never asked"]) as a:
        task = await a.finished(await a.start(limits={"tool_calls": 1}))
        assert task.status == "succeeded" and task.result == "Found it."
        assert len(a.gateway.requests) == 1  # the 2nd search is past the limit
        assert len(a.model.requests) == 1  # no finalise call


async def test_rerun_after_saved_exchange_is_not_unknown_outcome(tmp_path):
    calls: list = []
    async with agent(
        tmp_path,
        [finish("Done.")],
        tools=[SEND_SPEC],
        standalone=True,
        before_start=lambda pkg: _send_tool(pkg, calls),
    ) as a:
        block = tool_use("send_message", {"text": "hi"})

        async def cut_after_exchange(task_id):
            # an earlier run called the tool and saved the exchange, then crashed
            turn = {"kind": "model", "content": [block], "stop": "tool_use"}
            await a.store.save_turn(task_id, "turn0", turn)
            await a.store.append_event(task_id, "marker", {}, key="started:turn0:tool0")
            exchange = {"kind": "tool", "tool_use": block, "ok": True, "content": "{}"}
            await a.store.save_turn(task_id, "turn0:tool0", exchange)

        _before(a, cut_after_exchange)
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert calls == []
        assert a.messages.UNKNOWN_OUTCOME not in json.dumps(a.model.requests[0]["body"])
        done = [e for e in await a.events(task.id) if e.key == "turn0:tool0"]
        assert done[0].type == "tool_call" and done[0].data["ok"] is True


# ---- every task ends: unexpected errors, expiry


def _record_webhooks(a):
    """Record each `start_webhook` call (the agent has no webhook URL to send to)."""
    started = []
    real = a.durable.start_webhook

    async def start_webhook(task_id, event):
        started.append((task_id, event))
        await real(task_id, event)

    a.durable.start_webhook = start_webhook
    return started


@DBS
async def test_an_unexpected_error_fails_the_task(tmp_path, db):
    async with agent(tmp_path, [note(), search("a"), "never asked"], db=db) as a:
        started = _record_webhooks(a)

        async def broken(*args, **kwargs):
            raise RuntimeError("a bug")

        a.durable.tools.invoke = broken
        task = await a.finished(await a.start())
        assert task.status == "failed"
        assert task.error == a.messages.UNEXPECTED
        assert task.result.startswith("## Notes so far")  # the notes are kept
        events = await a.events(task.id)
        assert events[-1].key == "status:end"
        assert events[-1].data == {"status": "failed", "error": a.messages.UNEXPECTED}
        assert started == [(task.id, "failed")]
        assert len(a.model.requests) == 2


async def test_a_cancel_is_not_an_unexpected_error(tmp_path):
    slow = {**search("a"), "delay": 0.6}
    async with agent(tmp_path, [slow, "never asked"]) as a:
        task_id = await a.start()
        while not a.model.requests:
            await asyncio.sleep(0.02)
        await a.durable.cancel(task_id)  # DBOS stops the step mid-way
        await asyncio.sleep(1.5)
        task = await a.store.get(task_id)
        assert task.status == "running" and task.error is None  # not `failed`
        assert await a.store.event_seq(task_id, "status:end") is None


async def test_a_task_dequeued_after_a_day_is_interrupted(tmp_path):
    from datetime import UTC, datetime, timedelta

    async with agent(tmp_path, ["never asked"]) as a:
        later = datetime.now(UTC) + timedelta(hours=25)
        a.durable.now = lambda: later
        task = await a.finished(await a.start())
        assert task.status == "interrupted" and task.error == a.messages.EXPIRED
        assert a.model.requests == []
        events = await a.events(task.id)
        assert [e.key for e in events] == ["status:end"]


async def test_a_task_that_turns_a_day_old_mid_run_is_interrupted(tmp_path):
    from datetime import UTC, datetime, timedelta

    async with agent(tmp_path, [{**search("a"), "delay": 0.3}, "never asked"]) as a:
        task_id = await a.start()
        while not a.model.requests:
            await asyncio.sleep(0.02)
        later = datetime.now(UTC) + timedelta(hours=25)
        a.durable.now = lambda: later
        task = await a.finished(task_id)
        assert task.status == "interrupted" and task.error == a.messages.EXPIRED
        assert len(a.model.requests) == 1 and a.gateway.requests == []
        assert (await a.events(task_id))[-1].key == "status:end"


# ---- approvals: the task waits, durably, for a person's decision

APP_TOOLS = [
    *_c.TOOLS,
    {
        "name": "app_run",
        "description": "Run an action in an app.",
        "input_schema": {"type": "object", "additionalProperties": True},
    },
    {
        "name": "approval_status",
        "description": "Check an approval.",
        "input_schema": {
            "type": "object",
            "properties": {"approval_id": {"type": "string"}},
            "required": ["approval_id"],
        },
    },
]
WAITING_RESULT = {
    "ok": False,
    "status": "approval_required",
    "approval_id": "apr_1",
    "message": "Waiting for your approval in Zerolag.",
}


def _status(status, **kw):
    return {"approval_id": "apr_1", "status": status, "items": [], **kw}


def _fast_sleep(durable, log):
    async def sleeper(seconds):
        log.append(seconds)
        await asyncio.sleep(0.01)

    durable.sleeper = sleeper


def _app_run():
    return wants(tool_use("app_run", {"app": "gmail", "action": "send", "args": {}}))


async def test_waits_for_approval_then_continues_with_item_results(tmp_path):
    gw = FakeGateway(
        replies={
            "app_run": [WAITING_RESULT],
            "approval_status": [
                _status("pending"),
                _status("pending"),
                _status(
                    "done", items=[{"label": "Send it", "status": "ok", "result": {"id": "m1"}}]
                ),
            ],
        }
    )
    async with agent(tmp_path, [_app_run(), finish()], tools=APP_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(a.durable, slept)
        task = await a.finished(await a.start())
        assert task.status == "succeeded", task.error
        assert slept == [30, 30]
        assert gw.names() == ["app_run", "approval_status", "approval_status", "approval_status"]
        # the second turn sees the final item results, not the waiting message
        second = json.dumps(a.model.requests[1]["body"]["messages"])
        assert "m1" in second and "Send it" in second
        assert "approval_required" not in second
        events = await a.events(task.id)
        waiting = [e for e in events if e.type == "waiting"]
        assert [e.data["message"] for e in waiting] == ["Waiting for approval"] * 2
        assert waiting[-1].data["waited_s"] == 60
        # the wait isn't running time
        assert task.running_s < 5


async def test_rejection_ends_the_wait_with_the_sentence(tmp_path):
    rejected = _status(
        "rejected", message="You declined this action.", items=[{"label": "x", "status": "skipped"}]
    )
    gw = FakeGateway(replies={"app_run": [WAITING_RESULT], "approval_status": [rejected]})
    async with agent(tmp_path, [_app_run(), finish()], tools=APP_TOOLS, gateway=gw) as a:
        _fast_sleep(a.durable, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert "You declined this action." in json.dumps(a.model.requests[1]["body"]["messages"])


async def test_expired_approval_ends_the_wait(tmp_path):
    gw = FakeGateway(
        replies={
            "app_run": [WAITING_RESULT],
            "approval_status": [_status("expired", message="That approval expired.")],
        }
    )
    async with agent(tmp_path, [_app_run(), finish()], tools=APP_TOOLS, gateway=gw) as a:
        _fast_sleep(a.durable, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert "That approval expired." in json.dumps(a.model.requests[1]["body"]["messages"])


async def test_time_limit_excludes_the_wait(tmp_path):
    gw = FakeGateway(
        replies={
            "app_run": [WAITING_RESULT],
            "approval_status": [_status("pending")] * 3 + [_status("done")],
        }
    )
    async with agent(tmp_path, [_app_run(), finish()], tools=APP_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(a.durable, slept)
        # a one-minute limit; the wait covers 90 s of (recorded) waiting
        task = await a.finished(await a.start(limits={"time_minutes": 1}))
        assert task.status == "succeeded", task.error
        assert sum(slept) == 90
        events = await a.events(task.id)
        assert [e.data.get("waited_s") for e in events if e.type == "waiting"][-1] == 90


async def test_stop_during_the_wait_ends_cleanly(tmp_path):
    gw = FakeGateway(
        replies={"app_run": [WAITING_RESULT], "approval_status": [_status("pending")] * 50}
    )
    async with agent(tmp_path, [_app_run(), "never asked"], tools=APP_TOOLS, gateway=gw) as a:
        _fast_sleep(a.durable, [])
        task_id = await a.start()
        while "approval_status" not in gw.names():
            await asyncio.sleep(0.02)
        await a.store.set_status(task_id, "cancelled", error=a.messages.CANCELLED)
        await asyncio.sleep(0.5)
        polls = gw.names().count("approval_status")
        await asyncio.sleep(0.3)
        assert gw.names().count("approval_status") == polls  # it stopped polling
        assert len(a.model.requests) == 1
        assert (await a.store.get(task_id)).status == "cancelled"


async def test_a_wait_does_not_age_the_task_out(tmp_path):
    from datetime import UTC, datetime, timedelta

    gw = FakeGateway(
        replies={
            "app_run": [WAITING_RESULT],
            "approval_status": [_status("pending")] * 3 + [_status("done")],
        }
    )
    async with agent(tmp_path, [_app_run(), finish()], tools=APP_TOOLS, gateway=gw) as a:
        task_id = await a.start()
        real_now = datetime.now(UTC)
        clock = {"skew": 0.0}
        a.durable.now = lambda: real_now + timedelta(seconds=clock["skew"])

        async def sleeper(seconds):  # each wait step moves the clock on by 10 hours
            clock["skew"] += 10 * 3600
            # the wait's own start event is as old as the clock says
            from sqlalchemy import select

            taskstore = importlib.import_module(f"{a.pkg}.taskstore")
            async with a.store.sessions.begin() as s:
                q = select(taskstore.TaskEvent).where(taskstore.TaskEvent.key.like("%:waiting"))
                for event in (await s.execute(q)).scalars():
                    event.at = event.at - timedelta(hours=10)
            await asyncio.sleep(0.01)

        a.durable.sleeper = sleeper
        task = await a.finished(task_id)
        # 30 hours passed, all of it waiting: the task isn't aged out
        assert task.status == "succeeded", task.error
        assert task.result is not None


async def test_a_task_that_ages_without_waiting_is_still_interrupted_after_a_wait(tmp_path):
    from datetime import UTC, datetime, timedelta

    gw = FakeGateway(replies={"app_run": [WAITING_RESULT], "approval_status": [_status("done")]})
    async with agent(
        tmp_path, [_app_run(), search("a"), "never asked"], tools=APP_TOOLS, gateway=gw
    ) as a:
        task_id = await a.start()
        real_now = datetime.now(UTC)
        a.durable.now = lambda: real_now + timedelta(hours=25)  # aged, with next to no waiting
        task = await a.finished(task_id)
        assert task.status == "interrupted" and task.error == a.messages.EXPIRED


# ---- browser jobs: the task waits, durably, for the job to end

BROWSER_TOOLS = [
    *_c.TOOLS,
    {
        "name": "browser_task",
        "description": "Start a browser job.",
        "input_schema": {"type": "object", "additionalProperties": True},
    },
    {
        "name": "browser_status",
        "description": "Check a browser job.",
        "input_schema": {
            "type": "object",
            "properties": {"run_id": {"type": "string"}},
            "required": ["run_id"],
        },
    },
]
STARTED = {
    "ok": True,
    "run_id": "brw_1",
    "status": "running",
    "message": "The browser job started.",
}


def _job(status, **kw):
    return {"status": status, "needs": None, "note": "", **kw}


def _browser_run():
    return wants(tool_use("browser_task", {"goal": "Read the heading"}))


async def test_waits_for_a_browser_job_then_continues_with_its_result(tmp_path):
    gw = FakeGateway(
        replies={
            "browser_task": [STARTED],
            "browser_status": [
                _job("queued"),
                _job("waiting_approval", needs="approval"),
                _job("done", result="Example Domain"),
            ],
        }
    )
    async with agent(tmp_path, [_browser_run(), finish()], tools=BROWSER_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(a.durable, slept)
        task = await a.finished(await a.start())
        assert task.status == "succeeded", task.error
        assert slept == [15, 15]
        assert gw.names() == ["browser_task"] + ["browser_status"] * 3
        second = json.dumps(a.model.requests[1]["body"]["messages"])
        assert "Example Domain" in second and "The browser job started." not in second
        waiting = [e for e in await a.events(task.id) if e.type == "waiting"]
        assert [e.data["message"] for e in waiting] == ["Waiting for the browser job"] * 2
        assert waiting[-1].data["waited_s"] == 30
        assert task.running_s < 5


async def test_a_job_that_needs_the_person_records_the_takeover(tmp_path):
    gw = FakeGateway(
        replies={
            "browser_task": [STARTED],
            "browser_status": [_job("needs_you", needs="you"), _job("done", result="ok")],
        }
    )
    async with agent(tmp_path, [_browser_run(), finish()], tools=BROWSER_TOOLS, gateway=gw) as a:
        _fast_sleep(a.durable, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded", task.error
        messages = [e.data["message"] for e in await a.events(task.id) if e.type == "waiting"]
        assert "Waiting for you to take over in the live view" in messages


@pytest.mark.parametrize("status", ["error", "stopped"])
async def test_a_failed_or_stopped_job_ends_the_wait_with_its_sentence(tmp_path, status):
    gw = FakeGateway(
        replies={
            "browser_task": [STARTED],
            "browser_status": [_job(status, error="The browser job could not finish.")],
        }
    )
    async with agent(tmp_path, [_browser_run(), finish()], tools=BROWSER_TOOLS, gateway=gw) as a:
        _fast_sleep(a.durable, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        second = json.dumps(a.model.requests[1]["body"]["messages"])
        assert "The browser job could not finish." in second


async def test_time_limit_excludes_the_browser_wait(tmp_path):
    gw = FakeGateway(
        replies={
            "browser_task": [STARTED],
            "browser_status": [_job("running")] * 5 + [_job("done", result="x")],
        }
    )
    async with agent(tmp_path, [_browser_run(), finish()], tools=BROWSER_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(a.durable, slept)
        task = await a.finished(await a.start(limits={"time_minutes": 1}))
        assert task.status == "succeeded", task.error
        assert sum(slept) == 75
        events = await a.events(task.id)
        assert [e.data.get("waited_s") for e in events if e.type == "waiting"][-1] == 75
