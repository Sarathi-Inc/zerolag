"""The REST tasks API of a task agent inside Zerolag, end to end: a port of
`templates/task/tests/test_tasks_api.py` (plus the template's
`test_webhooks.py::test_secret_required_for_webhook_tasks`). The agent app is served by uvicorn
on the test's loop (`served`), so SSE streams for real; tasks run on Zerolag's DBOS.

Not ported here: `start_orphans` (the template's startup pass) is `durable.recover` inside
Zerolag (tests/agents/task/test_durable.py); the SIGTERM test is Task 12's drain test. The kill
test is an API restart in-process (DBOS shut down and launched again).
"""

import asyncio
import json

import httpx2
import pytest
from sqlalchemy import select

from agents.fakes import tool_use, wants
from agents.task.served import BATCH, PUBLIC, bare_task, served
from agents.task.test_research import finish, search
from zerolag.agents.models import NativeTask
from zerolag.agents.task import durable, service, workflows
from zerolag.assistant import runtime as jobs

HOOK = "https://hooks.example.com/x"


async def read_events(client, task_id, *, count=None, last_id=None, timeout=20.0):
    """`(events, closed)`: SSE events `{id, event, data}` (and `: comments` as
    `{"comment": …}`), until `count` events or the stream closes."""
    headers = {"Last-Event-ID": str(last_id)} if last_id is not None else {}
    out, closed = [], False
    async with asyncio.timeout(timeout):
        async with client.stream("GET", f"/v1/tasks/{task_id}/events", headers=headers) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            event: dict = {}
            async for line in r.aiter_lines():
                if line.startswith(":"):
                    out.append({"comment": line[1:].strip()})
                elif line == "":
                    if event:
                        event["data"] = json.loads(event["data"])
                        out.append(event)
                        event = {}
                        if count and len([e for e in out if "id" in e]) >= count:
                            return out, False
                else:
                    name, _, value = line.partition(": ")
                    event[name] = int(value) if name == "id" else value
            closed = True
    return out, closed


def ids(events):
    return [e["id"] for e in events if "id" in e]


# ---- start, poll, result


async def test_start_poll_result(running):
    report = "# Report\n\nShop 0 is fairest."
    async with served(running, [search("shop 0"), finish(report)]) as s:
        task = await s.create({"input": "Compare refund policies."})
        assert task["status"] == "queued" and task["shape"] == "research"
        assert "result" not in task
        assert set(task) >= {"id", "created_at", "usage", "limits", "progress", "error"}
        assert task["limits"] == {"time_minutes": 30, "tool_calls": 150, "cost_usd": 2.0}
        done = await s.done(task["id"])
        assert done["status"] == "succeeded" and done["result"] == report
        assert done["usage"]["tool_calls"] == 1 and done["usage"]["tokens_in"] > 0
        assert done["started_at"] and done["finished_at"]
        listed = (await s.client.get("/v1/tasks")).json()
        assert [t["id"] for t in listed["tasks"]] == [task["id"]]
        assert listed["next_cursor"] is None
        r = await s.client.get("/v1/tasks", params={"status": "queued"})
        assert r.json()["tasks"] == []
        stored = await s.store.get(task["id"])
        assert stored.build_id == s.store.build_id
        assert stored.plan_snapshot["concurrency"] == 3
        assert stored.plan_snapshot["item_concurrency"] == 4


async def test_unknown_task_404(running):
    async with served(running) as s:
        for method, path in (
            ("GET", "/v1/tasks/task_nope"),
            ("GET", "/v1/tasks/task_nope/items"),
            ("GET", "/v1/tasks/task_nope/events"),
            ("POST", "/v1/tasks/task_nope/cancel"),
        ):
            r = await s.client.request(method, path)
            assert r.status_code == 404
            assert r.json() == {"detail": s.messages.TASK_NOT_FOUND}


async def test_tasks_are_kept_per_agent(running):
    """Another agent's task (another scope) is a 404 here, and never listed."""
    async with served(running) as s, served(running) as other:
        theirs = await bare_task(other.store)
        r = await s.client.get(f"/v1/tasks/{theirs.id}")
        assert r.status_code == 404
        assert (await s.client.get("/v1/tasks")).json()["tasks"] == []


async def test_list_pages(running):
    async with served(running, [finish()] * 3) as s:
        made = [(await s.create({"input": f"q{i}"}))["id"] for i in range(3)]
        first = (await s.client.get("/v1/tasks", params={"limit": 2})).json()
        assert [t["id"] for t in first["tasks"]] == made[::-1][:2]
        second = (
            await s.client.get("/v1/tasks", params={"limit": 2, "cursor": first["next_cursor"]})
        ).json()
        assert [t["id"] for t in second["tasks"]] == [made[0]]
        assert second["next_cursor"] is None
        for params in ({"limit": 0}, {"limit": 101}, {"limit": "x"}, {"cursor": "x"}):
            r = await s.client.get("/v1/tasks", params=params)
            assert r.status_code == 400 and isinstance(r.json()["detail"], str)
        r = await s.client.get("/v1/tasks", params={"status": "nope"})
        assert r.status_code == 400


# ---- the body


async def test_body_is_strict(running):
    async with served(running) as s:
        m = s.messages
        cases = [
            ({"input": "x", "extra": 1}, m.UNKNOWN_FIELD.format(name="extra")),
            ({}, m.NEEDS_INPUT),
            ({"input": 5}, m.NEEDS_INPUT),
            ({"input": "x", "items": [1]}, m.NO_ITEMS),
            ({"input": "x", "instruction": 3}, m.BAD_INSTRUCTION),
            ({"input": "x", "limits": [1]}, m.BAD_LIMITS),
            ({"input": "x", "limits": {"tokens": 3}}, m.BAD_LIMITS),
            ({"input": "x", "webhook_url": 3}, m.BAD_WEBHOOK_URL),
        ]
        for body, sentence in cases:
            r = await s.client.post("/v1/tasks", json=body)
            assert (r.status_code, r.json()) == (400, {"detail": sentence}), body
        for raw in (
            b"not json",
            b"[1, 2]",
            b'{"input": NaN}',
            b'{"input": "q", "limits": {"cost_usd": 1e999}}',
            b'{"input": "q", "instruction": -1e999}',
        ):
            r = await s.client.post(
                "/v1/tasks", content=raw, headers={"content-type": "application/json"}
            )
            assert (r.status_code, r.json()) == (400, {"detail": m.BAD_BODY})
        big = json.dumps({"input": "x" * (3 * 1024 * 1024)})
        r = await s.client.post("/v1/tasks", content=big)
        assert (r.status_code, r.json()) == (413, {"detail": m.BODY_TOO_LARGE})
        r = await s.client.post(
            "/v1/tasks", json={"input": "x"}, headers={"Idempotency-Key": "k" * 256}
        )
        assert (r.status_code, r.json()) == (400, {"detail": m.BAD_IDEMPOTENCY_KEY})
        assert await s.store.count() == 0


async def test_batch_body(running):
    results = [wants(tool_use("finish", {"result": f"r{i}"})) for i in range(2)]
    async with served(running, results, task=BATCH) as s:
        m = s.messages
        r = await s.client.post("/v1/tasks", json={"input": "x"})
        assert (r.status_code, r.json()["detail"]) == (400, m.NEEDS_ITEMS)
        r = await s.client.post("/v1/tasks", json={"items": []})
        assert (r.status_code, r.json()["detail"]) == (400, m.ITEM_COUNT)
        r = await s.client.post("/v1/tasks", json={"items": ["x" * 17000]})
        assert (r.status_code, r.json()["detail"]) == (400, m.ITEM_TOO_LARGE.format(index=0))
        task = await s.create({"items": ["a", "b"], "instruction": "Find it."})
        assert task["shape"] == "batch" and task["progress"]["items_total"] == 2
        done = await s.done(task["id"])
        assert done["status"] == "succeeded"
        assert done["progress"]["items_done"] == 2
        page = (await s.client.get(f"/v1/tasks/{task['id']}/items", params={"limit": 1})).json()
        assert [i["index"] for i in page["items"]] == [0] and page["next_cursor"] == 0
        rest = (await s.client.get(f"/v1/tasks/{task['id']}/items", params={"cursor": 0})).json()
        assert [i["index"] for i in rest["items"]] == [1] and rest["next_cursor"] is None
        assert {i["status"] for i in page["items"] + rest["items"]} == {"succeeded"}
        stored = await s.store.get(task["id"])
        assert stored.plan_snapshot["item_concurrency"] == 2


# ---- idempotency, limits, webhooks, the queue


async def test_idempotency_same_and_conflict(running):
    async with served(running, [finish()]) as s:
        key = {"Idempotency-Key": "abc"}
        first = await s.create({"input": "q"}, key)
        again = await s.create({"input": "q"}, key, expect=200)
        assert again["id"] == first["id"]
        r = await s.client.post("/v1/tasks", json={"input": "other"}, headers=key)
        assert (r.status_code, r.json()) == (409, {"detail": s.messages.IDEMPOTENCY_CONFLICT})
        assert await s.store.count() == 1


async def test_request_limits_can_only_lower(running):
    async with served(running, [finish()] * 3) as s:
        m = s.messages
        low = await s.create({"input": "q", "limits": {"time_minutes": 5, "cost_usd": 0.5}})
        assert low["limits"] == {"time_minutes": 5, "tool_calls": 150, "cost_usd": 0.5}
        stored = await s.store.get(low["id"])
        assert stored.plan_snapshot["limits"]["time_s"] == 300
        same = {"time_minutes": 30, "tool_calls": 150, "cost_usd": 2.0}
        assert (await s.create({"input": "q", "limits": same}))["limits"] == same
        # plain words, never the request's field names
        cases = [
            (
                {"time_minutes": 31},
                "A task can't raise the agent's time limit (at most 30 minutes).",
            ),
            ({"tool_calls": 151}, "A task can't raise the agent's tool call limit (at most 150)."),
            ({"cost_usd": 2.5}, "A task can't raise the agent's cost limit (at most $2.00)."),
            ({"tool_calls": 0}, "A task's tool call limit must be more than zero."),
            ({"tool_calls": 0.5}, "A task's tool call limit must be more than zero."),
            ({"time_minutes": 0.001}, "A task's time limit must be more than zero."),
            ({"tool_calls": True}, "The tool call limit must be a number."),
            ({"cost_usd": "1"}, "The cost limit must be a number."),
            ({"tool_calls": 10**400}, m.limit_too_high("tool_calls", 150)),
            ({"tool_calls": -(10**400)}, m.limit_not_positive("tool_calls")),
        ]
        for limits, sentence in cases:
            r = await s.client.post("/v1/tasks", json={"input": "q", "limits": limits})
            assert (r.status_code, r.json()) == (400, {"detail": sentence}), limits
            assert "_" not in sentence, sentence


async def test_webhook_url_checked(running, monkeypatch):
    async with served(running, [finish()]) as s:
        m = s.messages
        for url in (
            "http://example.com/hook",
            "https://127.0.0.1/hook",
            "https://localhost/hook",
            "https://example.com:8443/hook",
            "https://example.com:80/hook",
            "not a url",
        ):
            r = await s.client.post("/v1/tasks", json={"input": "q", "webhook_url": url})
            assert (r.status_code, r.json()) == (400, {"detail": m.BAD_WEBHOOK_URL}), url
        monkeypatch.setattr(workflows, "webhook_resolver", lambda host: ["10.0.0.5"])
        r = await s.client.post("/v1/tasks", json={"input": "q", "webhook_url": HOOK})
        assert (r.status_code, r.json()) == (400, {"detail": m.BAD_WEBHOOK_URL})
        monkeypatch.setattr(workflows, "webhook_resolver", lambda host: [PUBLIC])
        await s.create({"input": "q", "webhook_url": HOOK})


@pytest.mark.parametrize("env", ["check", "deployed"])
async def test_secret_required_for_webhook_tasks(running, env):
    """The template's `test_webhooks.py::test_secret_required_for_webhook_tasks`: an agent
    without a webhook secret refuses a task with a webhook URL (deployed: none sealed on its
    runtime record)."""
    async with served(running, [finish()], webhook_secret=None, env=env) as s:
        r = await s.client.post("/v1/tasks", json={"input": "q", "webhook_url": HOOK})
        assert (r.status_code, r.json()) == (400, {"detail": s.messages.NO_WEBHOOK_SECRET})
        assert s.messages.NO_WEBHOOK_SECRET == "This agent has no webhook secret set."
        await s.create({"input": "q"})  # without a webhook it is fine


async def test_deployed_agent_with_a_sealed_secret_takes_webhooks(running):
    async with served(running, [finish()], env="deployed") as s:
        await s.create({"input": "q", "webhook_url": HOOK})


async def test_queue_full_429(running):
    slow = [{**finish(), "delay": 2}] * 3
    async with served(running, slow, task={"concurrency": 1}) as s:
        s.state.queue_cap = 1
        a = await s.create({"input": "a"})
        while (await s.store.get(a["id"])).status != "running":
            await asyncio.sleep(0.02)
        await s.create({"input": "b"})  # waits: the agent runs one at a time
        r = await s.client.post("/v1/tasks", json={"input": "c"})
        assert (r.status_code, r.json()) == (429, {"detail": s.messages.TOO_MANY_QUEUED})


async def test_draining_503(running):
    async with served(running) as s:
        service.set_draining(running, True)
        r = await s.client.post("/v1/tasks", json={"input": "a"})
        assert (r.status_code, r.json()) == (503, {"detail": s.messages.DRAINING})
        service.set_draining(running, False)
        await s.create({"input": "a"})


async def test_without_dbos_a_task_waits_queued(running):
    """DBOS not running (the API is starting or stopping): the task is stored queued, never
    refused; admission starts it once DBOS runs."""
    async with served(running, [finish()]) as s:
        await jobs.shutdown()
        try:
            task = await s.create({"input": "q"})
            assert task["status"] == "queued"
            assert (await s.store.get(task["id"])).workflow_id is None
        finally:
            await jobs.launch(running)
        await durable.recover(running)
        assert (await s.done(task["id"]))["status"] == "succeeded"


# ---- cancel


async def test_cancel_queued_never_starts(running):
    first = [search("q"), {**finish(), "delay": 1.0}]
    async with served(running, first, task={"concurrency": 1}) as s:
        one = await s.create({"input": "one"})
        two = await s.create({"input": "two"})
        r = await s.client.post(f"/v1/tasks/{two['id']}/cancel")
        assert r.status_code == 200
        assert r.json()["status"] == "cancelled" and r.json()["error"] == s.messages.CANCELLED
        assert (await s.done(one["id"]))["status"] == "succeeded"
        await asyncio.sleep(1.0)  # admission had time to hand it out
        after = await s.get(two["id"])
        assert after["status"] == "cancelled" and after["started_at"] is None
        events = await s.store.events_after(two["id"], 0)
        assert [(e.type, e.data["status"]) for e in events] == [("status", "cancelled")]
        assert len(s.model.requests) == 2  # the second task never asked the model
        again = await s.client.post(f"/v1/tasks/{two['id']}/cancel")
        assert again.status_code == 200 and again.json()["status"] == "cancelled"


async def test_cancel_running_research(running):
    replies = [search("q"), {**search("r"), "delay": 5}]
    async with served(running, replies) as s:
        task = await s.create({"input": "q"})
        while not s.gateway.requests:
            await asyncio.sleep(0.02)
        r = await s.client.post(f"/v1/tasks/{task['id']}/cancel")
        assert r.json()["status"] == "cancelled"
        done = await s.done(task["id"])
        assert done["status"] == "cancelled" and done["error"] == s.messages.CANCELLED
        events, closed = await read_events(s.client, task["id"])
        assert closed and events[-1]["data"] == {
            "status": "cancelled",
            "error": s.messages.CANCELLED,
        }


async def test_cancel_queued_batch_skips_items(running):
    slow = [{**wants(tool_use("finish", {"result": "r"})), "delay": 1.0}]
    async with served(running, slow, task={"shape": "batch", "concurrency": 1}) as s:
        one = await s.create({"items": ["a"]})
        two = await s.create({"items": ["x", "y"]})
        await s.client.post(f"/v1/tasks/{two['id']}/cancel")
        assert (await s.done(one["id"]))["status"] == "succeeded"
        done = await s.done(two["id"])
        assert done["status"] == "cancelled"
        assert done["result"] == {"items": 2, "succeeded": 0, "failed": [], "skipped": 2}


async def test_cancel_sets_the_status_before_the_workflow_is_cancelled(running, monkeypatch):
    """A stop between the two never leaves `recover` a cancelled workflow of a task still
    running (it would fork it again)."""
    seen = []
    real = durable.cancel

    async def cancel(app, task_id):
        async with app.state.sessionmaker() as db:
            seen.append(await db.scalar(select(NativeTask.status).where(NativeTask.id == task_id)))
        await real(app, task_id)

    monkeypatch.setattr(durable, "cancel", cancel)
    replies = [search("q"), {**search("r"), "delay": 3}]
    async with served(running, replies) as s:
        task = await s.create({"input": "q"})
        while not s.gateway.requests:
            await asyncio.sleep(0.02)
        await s.client.post(f"/v1/tasks/{task['id']}/cancel")
        assert seen == ["cancelled"]


def _has_tool_result(body) -> bool:
    return any(
        isinstance(m.get("content"), list)
        and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
        for m in body["messages"]
    )


async def test_cancel_a_batch_after_a_restart_cancels_its_items(running):
    """Through the REST route: after a restart the resumed items are children of the first
    workflow, not of the fork. A cancel ends their workflows CANCELLED at once and no model
    call starts after it; the parent still sweeps the items and writes the result."""
    from dbos import DBOS

    async with served(running, task={"shape": "batch", "item_concurrency": 2}) as s:

        def respond(body):
            if _has_tool_result(body):  # the second turn: slow, so the cancel lands in it
                return {**wants(tool_use("finish", {"result": "r"})), "delay": 3.0}
            return {**search("q"), "delay": 0.6}

        s.model.respond = respond
        task = await s.create({"items": ["a", "b", "c"]})
        while s.model.in_flight < 1:
            await asyncio.sleep(0.02)
        assert await durable.restart_task(running, task["id"])
        while (await s.store.get(task["id"])).workflow_id != f"{task['id']}@r1" or (
            task["id"] in durable._restarting
        ):
            await asyncio.sleep(0.02)
        resumed = await DBOS.list_workflows_async(
            workflow_id_prefix=f"{task['id']}:item",
            status=["PENDING", "ENQUEUED"],
            load_input=False,
            load_output=False,
        )
        assert resumed  # items waiting, children of the first workflow
        r = await s.client.post(f"/v1/tasks/{task['id']}/cancel")
        assert r.status_code == 200 and r.json()["status"] == "cancelled"
        asked = len(s.model.requests)
        for w in resumed:
            status = await DBOS.get_workflow_status_async(w.workflow_id)
            assert status.status == "CANCELLED", w.workflow_id
        await s.done(task["id"], timeout=30)
        deadline = asyncio.get_running_loop().time() + 30
        while (done := await s.get(task["id"]))["result"] is None:  # the parent's sweep
            assert asyncio.get_running_loop().time() < deadline, "no result"
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.0)
        assert len(s.model.requests) == asked  # nothing ran after the cancel
        assert done["status"] == "cancelled" and done["error"] == s.messages.CANCELLED
        assert done["result"]["items"] == 3 and done["result"]["succeeded"] == 0


# ---- events


async def test_events_stream_and_resume(running):
    replies = [search("a"), search("b"), search("c"), {**finish(), "delay": 0.5}]
    async with served(running, replies) as s:
        task = await s.create({"input": "q"})
        head, closed = await read_events(s.client, task["id"], count=3)
        assert ids(head) == [1, 2, 3] and not closed
        assert head[0]["event"] == "status" and head[0]["data"] == {"status": "running"}
        rest, closed = await read_events(s.client, task["id"], last_id=3)
        assert closed and ids(rest)[0] == 4
        assert rest[-1]["event"] == "status" and rest[-1]["data"]["status"] == "succeeded"
        full, closed = await read_events(s.client, task["id"])
        assert closed and ids(full) == list(range(1, len(ids(full)) + 1))
        assert ids(head) + ids(rest) == ids(full)
        r = await s.client.get(f"/v1/tasks/{task['id']}/events", headers={"Last-Event-ID": "x"})
        assert r.status_code == 400


async def test_events_arrive_while_the_task_runs(running):
    """The first events reach the client before the task ends (served directly; Task 8 does
    the same through the router)."""
    replies = [search("a"), {**finish(), "delay": 2.0}]
    async with served(running, replies) as s:
        task = await s.create({"input": "q"})
        head, _ = await read_events(s.client, task["id"], count=1)
        assert ids(head) == [1]
        assert (await s.store.get(task["id"])).status == "running"


async def test_events_hide_markers_and_keep_alive(running):
    async with served(running) as s:
        s.state.keepalive_s, s.state.poll_s = 0.1, 0.05
        task = await bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})
        await s.store.append_event(task.id, "marker", {"k": 1}, key="started:x")

        async def end_later():
            await asyncio.sleep(0.5)
            await s.store.append_event(task.id, "status", {"status": "succeeded"}, key="status:end")

        ending = asyncio.create_task(end_later())
        events, closed = await read_events(s.client, task.id)
        await ending
        assert closed
        assert [e.get("event") for e in events if "id" in e] == ["status", "status"]
        assert ids(events) == [1, 3]
        assert {"comment": "keep-alive"} in events


def test_event_constants_are_the_templates():
    assert service.KEEPALIVE_S == 15.0 and service.POLL_S == 0.5
    assert service.HIDDEN == frozenset({"marker"})
    assert service.QUEUE_CAP == 100 and service.MAX_KEY == 255


async def test_events_resume_across_an_api_restart(running):
    """The template's kill -9 test, as an API restart in-process: connect, stop DBOS, launch
    it again, reconnect with the last id: no gaps."""
    async with served(running) as s:
        task, _ = await s.store.create(
            input={"steps": 6, "delay": 0.4},
            items=None,
            instruction=None,
            limits={},
            webhook_url=None,
            idempotency_key=None,
            plan_snapshot={"shape": "research"},
        )
        ctx = await durable.task_ctx(running, task.id)
        await durable.start(running, ctx, task.id, "agents.task.noop_task")
        head, _ = await read_events(s.client, task.id, count=2)
        await jobs.shutdown()
        await jobs.launch(running)
        await durable.recover(running)
        tail, _ = await read_events(s.client, task.id, count=3, last_id=ids(head)[-1])
        seen = ids(head) + ids(tail)
        assert seen == list(range(1, len(seen) + 1))


async def test_events_end_when_the_api_drains(running):
    async with served(running) as s:
        s.state.poll_s = 0.05
        task = await bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})

        async def drain_later():
            await asyncio.sleep(0.3)
            service.set_draining(running, True)

        draining = asyncio.create_task(drain_later())
        events, closed = await read_events(s.client, task.id, timeout=5)
        await draining
        assert closed and ids(events) == [1]


async def test_events_close_when_the_final_event_is_missing(running):
    """A stop between a terminal status and its event: the stream still ends."""
    async with served(running) as s:
        s.state.poll_s = 0.05
        task = await bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})
        await s.store.set_status(task.id, "succeeded", result="r")
        events, closed = await read_events(s.client, task.id, timeout=5)
        assert closed and ids(events) == [1]


async def test_cancel_again_writes_what_a_stop_left_out(running):
    async with served(running, task=BATCH) as s:
        task = await bare_task(s.store, "batch")
        # the process stopped right after the status was written
        await s.store.set_status(task.id, "cancelled", error=s.messages.CANCELLED)
        r = await s.client.post(f"/v1/tasks/{task.id}/cancel")
        assert r.status_code == 200 and r.json()["status"] == "cancelled"
        assert r.json()["result"] == {"items": 2, "succeeded": 0, "failed": [], "skipped": 2}
        events = await s.store.events_after(task.id, 0)
        assert [(e.key, e.data) for e in events] == [
            ("status:end", {"status": "cancelled", "error": s.messages.CANCELLED})
        ]
        await s.client.post(f"/v1/tasks/{task.id}/cancel")
        assert len(await s.store.events_after(task.id, 0)) == 1


# ---- the rest


async def test_runs_endpoint_refuses(running):
    async with served(running) as s:
        r = await s.client.post("/v1/runs", json={"input": "hi"})
        assert (r.status_code, r.json()) == (400, {"detail": s.messages.USE_TASKS})


async def test_auth_required(running):
    async with served(running) as s:
        routes = [
            ("POST", "/v1/tasks"),
            ("GET", "/v1/tasks"),
            ("GET", "/v1/tasks/t"),
            ("GET", "/v1/tasks/t/items"),
            ("GET", "/v1/tasks/t/events"),
            ("POST", "/v1/tasks/t/cancel"),
            ("POST", "/v1/runs"),
        ]
        for method, path in routes:
            r = await s.client.request(method, path, headers={"Authorization": "Bearer nope"})
            assert r.status_code == 401, path
            async with httpx2.AsyncClient(base_url=str(s.client.base_url)) as bare:
                assert (await bare.request(method, path)).status_code == 401, path


@pytest.mark.parametrize("path", ["/v1/tasks", "/health"])
async def test_health_and_routes_exist(running, path):
    async with served(running) as s:
        r = await s.client.get(path)
        assert r.status_code == 200
