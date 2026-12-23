"""The research shape inside Zerolag, end to end in-process: a port of
`templates/task/tests/test_research.py`. The task runs on Zerolag's DBOS (`running`); a fake
model answers the Messages calls and a fake tool gateway the tool calls
(`make_native_task_agent`). The template's sqlite/postgres parametrisation is gone: there is
one Postgres. Its `standalone` tools (run in the agent) are gateway tools here; the
non-repeatable one is marked so in Zerolag's tool registry.

Review Focus 1 adds restarts: `restart_task` (Try's "Simulate a restart") and DBOS shut down
and launched again in-process (an API restart), mid tool call and during the finalise step.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from dbos import DBOS

from agents.fakes import MODEL_TOKEN, TOOLS, FakeGateway, tool_use, wants
from agents.task.native_agent import RESEARCH, make_native_task_agent
from zerolag.agents.task import durable, messages, workflows
from zerolag.agents.task.store import TaskEvent
from zerolag.agents.tools import ToolAdapter
from zerolag.assistant import runtime as jobs
from zerolag.tools import registry

CAP = (
    "Deployed agents have used their share of today's limit ($12.00). "
    "It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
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


def test_registered_as_the_research_shape():
    assert durable.SHAPE_WORKFLOWS["research"] == RESEARCH
    assert RESEARCH in jobs._WORKFLOWS
    assert durable.workflow_name(workflows.research_task) == RESEARCH
    for name in ("research_begin", "research_turn", "research_tool", "job_poll", "job_waited"):
        assert f"agents.task.{name}" in jobs._EXTRA_STEPS
    for name in ("research_finalise", "research_fail", "task_error"):
        assert f"agents.task.{name}" in jobs._EXTRA_STEPS


def test_constants_are_the_templates():
    assert workflows.MAX_CALLS_PER_TURN == 12
    assert workflows.APPROVAL_POLL_S == 30
    assert workflows.BROWSER_POLL_S == 15


def test_sending_tools_are_not_repeatable_in_the_api(app):
    """The guard reads Zerolag's own registry: the API registers the tools that may send or
    start a job as not safe to repeat."""
    for name in ("app_run", "browser_task"):
        assert registry.REGISTRY[name].repeatable is False
    assert registry.REGISTRY["web_search"].repeatable is True


def test_launch_imports_the_workflows():
    import inspect

    assert "zerolag.agents.task.workflows" in inspect.getsource(jobs.launch)


@pytest.mark.parametrize("env", ["check", "deployed"])
async def test_research_happy_path(running, env):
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
    async with make_native_task_agent(running, replies, env=env) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "succeeded", task.error
        assert task.result == report
        assert task.tool_calls == 2  # internal tools aren't counted
        assert a.gateway.names() == ["web_search", "web_search"]
        assert a.gateway.requests[0]["headers"]["x-zerolag-run-id"] == task_id
        # models and tools only through Zerolag's gateway, with the agent's own token
        assert a.gateway.requests[0]["headers"]["authorization"] == f"Bearer {MODEL_TOKEN}"
        assert a.model.requests[0]["headers"]["authorization"] == f"Bearer {MODEL_TOKEN}"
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
        assert messages.UNKNOWN_OUTCOME not in json.dumps(last)
        assert last["system"].startswith(a.config.prompt.rstrip())


async def test_stops_at_tool_call_limit(running):
    replies = [search("a", "b"), search("c", "d"), "Partial report from notes."]
    async with make_native_task_agent(running, replies) as a:
        task_id = await a.start(limits={"tool_calls": 3})
        task = await a.finished(task_id)
        assert task.status == "stopped"
        assert task.error == messages.STOPPED_CALLS.format(n=3)
        assert task.result == "Partial report from notes."
        assert len(a.gateway.requests) == 3  # the 4th call is never made
        assert len(a.model.requests) == 3
        assert "tools" not in a.model.requests[2]["body"]  # finalise: no tools
        types = [e.type for e in await a.events(task_id)]
        assert "limit" in types and types[-1] == "status"


async def test_stops_at_cost_limit(running):
    replies = [search("a", cost=0.6), search("b", cost=0.6), "Partial.", search("c")]
    async with make_native_task_agent(running, replies) as a:
        task_id = await a.start(limits={"cost_usd": 1.0})
        task = await a.finished(task_id)
        assert task.status == "stopped"
        assert task.error == messages.STOPPED_COST.format(usd=1.0)
        assert task.result == "Partial."
        assert len(a.model.requests) == 3  # two turns and the finalise call; no 3rd turn
        assert "tools" not in a.model.requests[2]["body"]
        assert len(a.gateway.requests) == 1  # checked before the 2nd turn's tool call too
        assert task.cost_usd == pytest.approx(1.2)


async def test_model_error_fails_keeping_notes(running):
    async with make_native_task_agent(running, [note(), (400, "The request was invalid.")]) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "failed"
        assert task.error == "The model call failed (400): The request was invalid."
        assert [n.text for n in await a.store.notes(task_id)] == ["Shop 0 refunds within 30 days."]
        assert "Shop 0 refunds within 30 days." in task.result
        assert len(a.model.requests) == 2


async def test_daily_cap_stops_with_partial(running):
    replies = [note(), (429, CAP, {"x-should-retry": "false"}), "never asked"]
    async with make_native_task_agent(running, replies) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "stopped"
        assert task.error == CAP
        assert "Shop 0 refunds within 30 days." in task.result
        assert "https://shop0.example" in task.result
        assert len(a.model.requests) == 2  # no retry and no finalise call


async def test_resumed_task_tools_narrowed(running):
    replies = [wants(tool_use("read_page", {"url": "https://shop0.example"})), finish()]
    async with make_native_task_agent(running, replies, tools=TOOLS[:1]) as a:
        task_id = await a.start(tools=["web_search", "read_page"])
        task = await a.finished(task_id)
        assert task.status == "succeeded"
        assert set(a.offered(0)) == {"web_search", "update_plan", "write_note", "finish"}
        assert a.gateway.requests == []  # read_page isn't offered, so it isn't called
        result = a.model.requests[1]["body"]["messages"][-1]["content"][0]
        assert result["is_error"] is True and "read_page" in result["content"]


async def test_tools_added_since_the_snapshot_are_not_offered(running):
    async with make_native_task_agent(running, [finish()]) as a:
        task_id = await a.start(tools=["web_search"])
        assert (await a.finished(task_id)).status == "succeeded"
        assert "read_page" not in a.offered(0)


async def test_empty_reply_retried_then_fails(running):
    empty = {"content": [], "stop_reason": "max_tokens"}
    async with make_native_task_agent(running, [note(), empty, empty, "never asked"]) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "failed"
        assert task.error == "The model returned no text (stop reason: max_tokens)."
        assert len(a.model.requests) == 3  # the empty turn was tried once more, then no more
        assert len(await a.store.notes(task_id)) == 1


async def test_empty_reply_retried_once_then_carries_on(running):
    empty = {"content": [], "stop_reason": "max_tokens"}
    async with make_native_task_agent(running, [empty, finish("Done.")]) as a:
        task_id = await a.start()
        task = await a.finished(task_id)
        assert task.status == "succeeded" and task.result == "Done."


async def test_text_reply_finishes_a_text_task(running):
    async with make_native_task_agent(running, ["Here is the report."]) as a:
        task = await a.finished(await a.start())
        assert task.status == "succeeded" and task.result == "Here is the report."


async def test_json_finish_is_validated(running):
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
    }
    replies = [
        wants(tool_use("finish", {"result": {"wrong": 1}})),
        wants(tool_use("finish", {"result": {"answer": "Shop 0"}})),
    ]
    async with make_native_task_agent(
        running, replies, task={"output": "json"}, output={"format": "json", "schema": schema}
    ) as a:
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert task.result == {"answer": "Shop 0"}
        finish_spec = next(t for t in a.model.requests[0]["body"]["tools"] if t["name"] == "finish")
        assert finish_spec["input_schema"]["properties"]["result"] == schema
        refused = a.model.requests[1]["body"]["messages"][-1]["content"][0]
        assert refused["is_error"] is True


async def test_cancel_stops_without_finalising(running):
    slow = {**search("a"), "delay": 0.6}
    async with make_native_task_agent(running, [slow, "never asked"]) as a:
        task_id = await a.start()
        while not a.model.requests:
            await asyncio.sleep(0.02)
        await a.store.set_status(task_id, "cancelled", error=messages.CANCELLED)
        await asyncio.sleep(1.5)
        assert len(a.model.requests) == 1
        assert a.gateway.requests == []
        task = await a.store.get(task_id)
        assert task.status == "cancelled" and task.result is None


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


@pytest.fixture
def send_tool(monkeypatch):
    """A test-only tool that isn't safe to repeat, in Zerolag's tool registry (the gateway
    runs it: here the fake gateway answers)."""

    async def run(data, ctx):
        return registry.ToolResult(ok=True, result={"sent": True})

    tool = registry.ToolDef(
        "send_message", "Send a message.", SEND_SPEC["input_schema"], run, repeatable=False
    )
    monkeypatch.setitem(registry.REGISTRY, "send_message", tool)


def sends(a) -> int:
    return a.gateway.names().count("send_message")


async def test_unknown_outcome_guard(running, send_tool):
    replies = [wants(tool_use("send_message", {"text": "hi"})), finish("Done.")]
    async with make_native_task_agent(running, replies, tools=[SEND_SPEC]) as a:

        async def after_marker(task_id):
            # as if a first run of the step had started the tool and then crashed
            await a.store.append_event(
                task_id, "marker", {"name": "send_message"}, key="started:turn0:tool0"
            )

        task = await a.finished(await a.start(before=after_marker))
        assert task.status == "succeeded"
        assert sends(a) == 0  # never called
        result = a.model.requests[1]["body"]["messages"][-1]["content"][0]
        assert result["is_error"] is True
        assert messages.UNKNOWN_OUTCOME in result["content"]
        done = [e for e in await a.events(task.id) if e.key == "turn0:tool0"]
        assert done[0].data["error"] == messages.UNKNOWN_OUTCOME


async def test_non_repeatable_tool_records_a_marker_before_running(running, send_tool):
    replies = [wants(tool_use("send_message", {"text": "hi"})), finish("Done.")]
    async with make_native_task_agent(running, replies, tools=[SEND_SPEC]) as a:
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert [r["body"] for r in a.gateway.requests] == [{"text": "hi"}]
        events = await a.events(task.id)
        keys = [e.key for e in events]
        assert keys.index("started:turn0:tool0") < keys.index("turn0:tool0")
        marker = events[keys.index("started:turn0:tool0")]
        assert marker.type == "marker"  # not a tool_call: the event stream leaves it out
        assert [e.type for e in events].count("tool_call") == 1


async def test_repeatable_tools_write_no_marker(running):
    async with make_native_task_agent(running, [search("a"), finish()]) as a:
        task = await a.finished(await a.start())
        keys = [e.key or "" for e in await a.events(task.id)]
        assert not any(k.startswith("started:") for k in keys)


async def test_model_is_built_without_sdk_retries(running):
    async with make_native_task_agent(running, []) as a:
        task_id = await a.start(before=_never_start(a))
        ctx = await workflows.task_context(running, task_id)
        assert ctx.model._client.max_retries == 0
        assert isinstance(ctx.tools, ToolAdapter)


def _never_start(a):
    async def cancel(task_id):  # ended while queued: its workflow ends at once
        await a.store.set_status(task_id, "cancelled", error=messages.CANCELLED)

    return cancel


async def test_rerun_turn_reuses_the_saved_reply(running):
    async with make_native_task_agent(running, ["never asked"]) as a:
        block = tool_use("finish", {"report": "From the first run."})

        async def saved(task_id):
            content = {"kind": "model", "content": [block], "stop": "tool_use"}
            await a.store.save_turn(task_id, "turn0", content)

        task = await a.finished(await a.start(before=saved))
        assert task.status == "succeeded" and task.result == "From the first run."
        assert a.model.requests == []  # not billed twice


async def test_rerun_tool_step_after_its_event_does_not_call_again(running):
    async with make_native_task_agent(running, [finish("Done.")]) as a:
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

        task = await a.finished(await a.start(before=done))
        assert task.status == "succeeded"
        assert a.gateway.requests == []
        assert [e.type for e in await a.events(task.id)].count("tool_call") == 1


async def test_finish_in_the_turn_that_reaches_a_limit_is_kept(running):
    reply = wants(
        tool_use("web_search", {"query": "a"}),
        tool_use("web_search", {"query": "b"}),
        tool_use("finish", {"report": "Found it."}),
    )
    async with make_native_task_agent(running, [reply, "never asked"]) as a:
        task = await a.finished(await a.start(limits={"tool_calls": 1}))
        assert task.status == "succeeded" and task.result == "Found it."
        assert len(a.gateway.requests) == 1  # the 2nd search is past the limit
        assert len(a.model.requests) == 1  # no finalise call


async def test_rerun_after_saved_exchange_is_not_unknown_outcome(running, send_tool):
    async with make_native_task_agent(running, [finish("Done.")], tools=[SEND_SPEC]) as a:
        block = tool_use("send_message", {"text": "hi"})

        async def cut_after_exchange(task_id):
            # an earlier run called the tool and saved the exchange, then crashed
            turn = {"kind": "model", "content": [block], "stop": "tool_use"}
            await a.store.save_turn(task_id, "turn0", turn)
            await a.store.append_event(task_id, "marker", {}, key="started:turn0:tool0")
            exchange = {"kind": "tool", "tool_use": block, "ok": True, "content": "{}"}
            await a.store.save_turn(task_id, "turn0:tool0", exchange)

        task = await a.finished(await a.start(before=cut_after_exchange))
        assert task.status == "succeeded"
        assert sends(a) == 0
        assert messages.UNKNOWN_OUTCOME not in json.dumps(a.model.requests[0]["body"])
        done = [e for e in await a.events(task.id) if e.key == "turn0:tool0"]
        assert done[0].type == "tool_call" and done[0].data["ok"] is True


# ---- every task ends: unexpected errors, expiry


def _record_webhooks(monkeypatch):
    """Record each `start_webhook` call (the agent has no webhook URL to send to)."""
    started = []
    real = durable.start_webhook

    async def start_webhook(app, ctx, task_id, event):
        started.append((task_id, event))
        await real(app, ctx, task_id, event)

    monkeypatch.setattr(durable, "start_webhook", start_webhook)
    return started


async def test_an_unexpected_error_fails_the_task(running, monkeypatch):
    async with make_native_task_agent(running, [note(), search("a"), "never asked"]) as a:
        started = _record_webhooks(monkeypatch)

        async def broken(*args, **kwargs):
            raise RuntimeError("a bug")

        monkeypatch.setattr(ToolAdapter, "invoke", broken)
        task = await a.finished(await a.start())
        assert task.status == "failed"
        assert task.error == messages.UNEXPECTED
        assert task.result.startswith("## Notes so far")  # the notes are kept
        events = await a.events(task.id)
        assert events[-1].key == "status:end"
        assert events[-1].data == {"status": "failed", "error": messages.UNEXPECTED}
        assert started == [(task.id, "failed")]
        assert len(a.model.requests) == 2


async def test_a_cancel_is_not_an_unexpected_error(running):
    slow = {**search("a"), "delay": 0.6}
    async with make_native_task_agent(running, [slow, "never asked"]) as a:
        task_id = await a.start()
        while not a.model.requests:
            await asyncio.sleep(0.02)
        await durable.cancel(running, task_id)  # no step starts after it
        await asyncio.sleep(1.5)
        task = await a.store.get(task_id)
        assert task.status == "running" and task.error is None  # not `failed`
        assert await a.store.event_seq(task_id, "status:end") is None
        assert a.gateway.requests == []


async def test_a_task_dequeued_after_a_day_is_interrupted(running, monkeypatch):
    async with make_native_task_agent(running, ["never asked"]) as a:
        later = datetime.now(UTC) + timedelta(hours=25)
        monkeypatch.setattr(workflows, "clock", lambda: later)
        task = await a.finished(await a.start())
        assert task.status == "interrupted" and task.error == messages.EXPIRED
        assert a.model.requests == []
        events = await a.events(task.id)
        assert [e.key for e in events] == ["status:end"]


async def test_a_task_that_turns_a_day_old_mid_run_is_interrupted(running, monkeypatch):
    async with make_native_task_agent(running, [{**search("a"), "delay": 0.3}, "never"]) as a:
        task_id = await a.start()
        while not a.model.requests:
            await asyncio.sleep(0.02)
        later = datetime.now(UTC) + timedelta(hours=25)
        monkeypatch.setattr(workflows, "clock", lambda: later)
        task = await a.finished(task_id)
        assert task.status == "interrupted" and task.error == messages.EXPIRED
        assert len(a.model.requests) == 1 and a.gateway.requests == []
        assert (await a.events(task_id))[-1].key == "status:end"


# ---- approvals: the task waits, durably, for a person's decision

APP_TOOLS = [
    *TOOLS,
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


def _fast_sleep(monkeypatch, log):
    async def sleeper(seconds):
        log.append(seconds)
        await asyncio.sleep(0.01)

    monkeypatch.setattr(durable, "sleeper", sleeper)


def _app_run():
    return wants(tool_use("app_run", {"app": "gmail", "action": "send", "args": {}}))


async def test_waits_for_approval_then_continues_with_item_results(running, monkeypatch):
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
    replies = [_app_run(), finish()]
    async with make_native_task_agent(running, replies, tools=APP_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(monkeypatch, slept)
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


async def test_rejection_ends_the_wait_with_the_sentence(running, monkeypatch):
    rejected = _status(
        "rejected", message="You declined this action.", items=[{"label": "x", "status": "skipped"}]
    )
    gw = FakeGateway(replies={"app_run": [WAITING_RESULT], "approval_status": [rejected]})
    replies = [_app_run(), finish()]
    async with make_native_task_agent(running, replies, tools=APP_TOOLS, gateway=gw) as a:
        _fast_sleep(monkeypatch, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert "You declined this action." in json.dumps(a.model.requests[1]["body"]["messages"])


async def test_expired_approval_ends_the_wait(running, monkeypatch):
    gw = FakeGateway(
        replies={
            "app_run": [WAITING_RESULT],
            "approval_status": [_status("expired", message="That approval expired.")],
        }
    )
    replies = [_app_run(), finish()]
    async with make_native_task_agent(running, replies, tools=APP_TOOLS, gateway=gw) as a:
        _fast_sleep(monkeypatch, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        assert "That approval expired." in json.dumps(a.model.requests[1]["body"]["messages"])


async def test_time_limit_excludes_the_wait(running, monkeypatch):
    gw = FakeGateway(
        replies={
            "app_run": [WAITING_RESULT],
            "approval_status": [_status("pending")] * 3 + [_status("done")],
        }
    )
    replies = [_app_run(), finish()]
    async with make_native_task_agent(running, replies, tools=APP_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(monkeypatch, slept)
        # a one-minute limit; the wait covers 90 s of (recorded) waiting
        task = await a.finished(await a.start(limits={"time_minutes": 1}))
        assert task.status == "succeeded", task.error
        assert sum(slept) == 90
        events = await a.events(task.id)
        assert [e.data.get("waited_s") for e in events if e.type == "waiting"][-1] == 90


async def test_stop_during_the_wait_ends_cleanly(running, monkeypatch):
    gw = FakeGateway(
        replies={"app_run": [WAITING_RESULT], "approval_status": [_status("pending")] * 50}
    )
    replies = [_app_run(), "never asked"]
    async with make_native_task_agent(running, replies, tools=APP_TOOLS, gateway=gw) as a:
        _fast_sleep(monkeypatch, [])
        task_id = await a.start()
        while "approval_status" not in gw.names():
            await asyncio.sleep(0.02)
        await a.store.set_status(task_id, "cancelled", error=messages.CANCELLED)
        await asyncio.sleep(0.5)
        polls = gw.names().count("approval_status")
        await asyncio.sleep(0.3)
        assert gw.names().count("approval_status") == polls  # it stopped polling
        assert len(a.model.requests) == 1
        assert (await a.store.get(task_id)).status == "cancelled"


async def test_a_wait_does_not_age_the_task_out(running, monkeypatch):
    from sqlalchemy import select

    gw = FakeGateway(
        replies={
            "app_run": [WAITING_RESULT],
            "approval_status": [_status("pending")] * 3 + [_status("done")],
        }
    )
    replies = [_app_run(), finish()]
    async with make_native_task_agent(running, replies, tools=APP_TOOLS, gateway=gw) as a:
        task_id = await a.start()
        real_now = datetime.now(UTC)
        clock = {"skew": 0.0}
        monkeypatch.setattr(workflows, "clock", lambda: real_now + timedelta(seconds=clock["skew"]))

        async def sleeper(seconds):  # each wait step moves the clock on by 10 hours
            clock["skew"] += 10 * 3600
            # the wait's own start event is as old as the clock says
            async with a.store.sessions.begin() as s:
                q = select(TaskEvent).where(TaskEvent.key.like("%:waiting"))
                for event in (await s.execute(q)).scalars():
                    event.at = event.at - timedelta(hours=10)
            await asyncio.sleep(0.01)

        monkeypatch.setattr(durable, "sleeper", sleeper)
        task = await a.finished(task_id)
        # 30 hours passed, all of it waiting: the task isn't aged out
        assert task.status == "succeeded", task.error
        assert task.result is not None


async def test_a_task_that_ages_without_waiting_is_still_interrupted_after_a_wait(
    running, monkeypatch
):
    gw = FakeGateway(replies={"app_run": [WAITING_RESULT], "approval_status": [_status("done")]})
    replies = [_app_run(), search("a"), "never asked"]
    async with make_native_task_agent(running, replies, tools=APP_TOOLS, gateway=gw) as a:
        task_id = await a.start()
        real_now = datetime.now(UTC)
        later = real_now + timedelta(hours=25)  # aged, with next to no waiting
        monkeypatch.setattr(workflows, "clock", lambda: later)
        task = await a.finished(task_id)
        assert task.status == "interrupted" and task.error == messages.EXPIRED


# ---- browser jobs: the task waits, durably, for the job to end

BROWSER_TOOLS = [
    *TOOLS,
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


async def test_waits_for_a_browser_job_then_continues_with_its_result(running, monkeypatch):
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
    replies = [_browser_run(), finish()]
    async with make_native_task_agent(running, replies, tools=BROWSER_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(monkeypatch, slept)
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


async def test_a_job_that_needs_the_person_records_the_takeover(running, monkeypatch):
    gw = FakeGateway(
        replies={
            "browser_task": [STARTED],
            "browser_status": [_job("needs_you", needs="you"), _job("done", result="ok")],
        }
    )
    replies = [_browser_run(), finish()]
    async with make_native_task_agent(running, replies, tools=BROWSER_TOOLS, gateway=gw) as a:
        _fast_sleep(monkeypatch, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded", task.error
        found = [e.data["message"] for e in await a.events(task.id) if e.type == "waiting"]
        assert "Waiting for you to take over in the live view" in found


@pytest.mark.parametrize("status", ["error", "stopped"])
async def test_a_failed_or_stopped_job_ends_the_wait_with_its_sentence(
    running, monkeypatch, status
):
    gw = FakeGateway(
        replies={
            "browser_task": [STARTED],
            "browser_status": [_job(status, error="The browser job could not finish.")],
        }
    )
    replies = [_browser_run(), finish()]
    async with make_native_task_agent(running, replies, tools=BROWSER_TOOLS, gateway=gw) as a:
        _fast_sleep(monkeypatch, [])
        task = await a.finished(await a.start())
        assert task.status == "succeeded"
        second = json.dumps(a.model.requests[1]["body"]["messages"])
        assert "The browser job could not finish." in second


async def test_time_limit_excludes_the_browser_wait(running, monkeypatch):
    gw = FakeGateway(
        replies={
            "browser_task": [STARTED],
            "browser_status": [_job("running")] * 5 + [_job("done", result="x")],
        }
    )
    replies = [_browser_run(), finish()]
    async with make_native_task_agent(running, replies, tools=BROWSER_TOOLS, gateway=gw) as a:
        slept: list[float] = []
        _fast_sleep(monkeypatch, slept)
        task = await a.finished(await a.start(limits={"time_minutes": 1}))
        assert task.status == "succeeded", task.error
        assert sum(slept) == 75
        events = await a.events(task.id)
        assert [e.data.get("waited_s") for e in events if e.type == "waiting"][-1] == 75


# ---- Review Focus 1: restarts mid tool call and during the finalise step


def _gapless(events) -> None:
    seqs = [e.seq for e in events]
    assert seqs == list(range(1, len(seqs) + 1)), seqs
    keys = [e.key for e in events if e.key]
    assert len(keys) == len(set(keys)), keys  # no keyed event twice


async def _until(check, timeout: float = 20.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if await check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


async def _relaunch(app) -> None:
    """An API restart: DBOS stops (the step in flight is cut off) and starts again."""
    await jobs.shutdown()
    await jobs.launch(app)
    await durable.recover(app)


async def test_restart_mid_tool_no_duplicate_call(running, send_tool):
    """`restart_task` while a non-repeatable call is in flight: the call finishes and is
    recorded before the fork, which carries on from the next step; the tool runs once and
    no event is written twice."""
    gw = FakeGateway(delay=0.8)
    replies = [wants(tool_use("send_message", {"text": "hi"})), finish("Sent.")]
    async with make_native_task_agent(running, replies, tools=[SEND_SPEC], gateway=gw) as a:
        task_id = await a.start()
        await _until(lambda: _sync(sends(a) == 1))  # the call is in flight
        assert await durable.restart_task(running, task_id) is True
        task = await a.finished(task_id)
        assert task.status == "succeeded" and task.result == "Sent."
        assert task.workflow_id == f"{task_id}@r1"
        assert sends(a) == 1
        assert len(a.model.requests) == 2  # the first turn's reply wasn't asked for again
        events = await a.events(task_id)
        _gapless(events)
        done = [e for e in events if e.key == "turn0:tool0"]
        assert done[0].data["ok"] is True  # it happened, and the model was told so
        assert messages.UNKNOWN_OUTCOME not in json.dumps(a.model.requests[1]["body"])


async def test_api_restart_mid_tool_never_calls_a_non_repeatable_tool_twice(running, send_tool):
    """An API restart cuts the call off mid-flight: the step runs again on relaunch, finds
    its marker without the exchange, and says the outcome is unknown instead of a 2nd call."""
    gw = FakeGateway(delay=1.5)
    replies = [wants(tool_use("send_message", {"text": "hi"})), finish("Checked.")]
    async with make_native_task_agent(running, replies, tools=[SEND_SPEC], gateway=gw) as a:
        task_id = await a.start()
        await _until(lambda: _sync(sends(a) == 1))
        await _relaunch(running)
        task = await a.finished(task_id)
        assert task.status == "succeeded" and task.result == "Checked."
        assert task.workflow_id == task_id  # DBOS resumed the same workflow
        assert sends(a) == 1
        assert len(a.model.requests) == 2  # the saved first turn was reused
        result = a.model.requests[1]["body"]["messages"][-1]["content"][0]
        assert result["is_error"] is True and messages.UNKNOWN_OUTCOME in result["content"]
        _gapless(await a.events(task_id))


async def test_api_restart_mid_repeatable_tool_calls_it_again(running):
    """A read-only tool cut off mid-flight is simply called again."""
    gw = FakeGateway(delay=1.5)
    async with make_native_task_agent(running, [search("a"), finish()], gateway=gw) as a:
        task_id = await a.start()
        await _until(lambda: _sync(len(gw.requests) == 1))
        await _relaunch(running)
        gw.delay = 0
        task = await a.finished(task_id)
        assert task.status == "succeeded"
        assert gw.names() == ["web_search", "web_search"]
        events = await a.events(task_id)
        assert [e.type for e in events].count("tool_call") == 1
        _gapless(events)


async def test_restart_during_finalise(running):
    """A limit reached; `restart_task` while the finalise model call is in flight: the step
    finishes once (one finalise call) and is recorded before anything is cancelled, the task
    ends `stopped` with its partial result, and nothing runs again afterwards."""
    slow_final = {"text": "Partial from notes.", "stop_reason": "end_turn", "delay": 0.8}
    replies = [search("a"), slow_final, "never asked"]
    async with make_native_task_agent(running, replies) as a:
        task_id = await a.start(limits={"tool_calls": 1})
        await _until(lambda: _sync(len(a.model.requests) == 2))  # finalise is in flight
        assert await durable.restart_task(running, task_id) is True
        task = await a.finished(task_id)
        assert task.status == "stopped"
        assert task.error == messages.STOPPED_CALLS.format(n=1)
        assert task.result == "Partial from notes."
        assert len(a.model.requests) == 2  # the finalise call made once
        assert "tools" not in a.model.requests[1]["body"]
        events = await a.events(task_id)
        _gapless(events)
        assert [e.type for e in events].count("limit") == 1
        assert events[-1].key == "status:end"
        # the finalise step ended the task, so the restart forks nothing that runs again
        await asyncio.sleep(0.5)
        assert len(a.model.requests) == 2
        assert [e.seq for e in await a.events(task_id)] == [e.seq for e in events]
        fork = await DBOS.get_workflow_status_async(f"{task_id}@r1")
        assert fork is None or fork.status in ("SUCCESS", "CANCELLED")


async def test_api_restart_during_finalise(running):
    """An API restart cuts the finalise call off: it is asked again on relaunch (a model
    call is safe to repeat) and the task ends `stopped` once, with no event twice."""
    slow_final = {"text": "Cut off.", "stop_reason": "end_turn", "delay": 1.5}
    replies = [search("a"), slow_final, "Partial, second try."]
    async with make_native_task_agent(running, replies) as a:
        task_id = await a.start(limits={"tool_calls": 1})
        await _until(lambda: _sync(len(a.model.requests) == 2))
        await _relaunch(running)
        task = await a.finished(task_id)
        assert task.status == "stopped" and task.result == "Partial, second try."
        assert len(a.model.requests) == 3
        events = await a.events(task_id)
        _gapless(events)
        assert [e.type for e in events].count("limit") == 1
        assert [e.key for e in events].count("status:end") == 1


async def _sync(value: bool) -> bool:
    return value
