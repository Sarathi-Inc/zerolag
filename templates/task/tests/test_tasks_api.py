"""The REST tasks API, end to end: the real app served by uvicorn on the test's event loop
(so SSE streams for real), a fake model and a fake tool gateway (as test_research)."""

import asyncio
import importlib
import importlib.util
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
import uvicorn

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_r = _load("templates_task_test_research_for_api", HERE / "test_research.py")
H = _load("task_durability_harness_for_api", HERE / "durability" / "harness.py")
agent, DBS, tool_use, wants, finish, search = (
    _r.agent,
    _r.DBS,
    _r.tool_use,
    _r.wants,
    _r.finish,
    _r.search,
)
BATCH = {"task": {"shape": "batch", "item_concurrency": 2}}
AUTH = {"Authorization": "Bearer k"}
PUBLIC = "93.184.216.34"


class Served:
    def __init__(self, a, client):
        self.a, self.client = a, client
        self.app, self.store, self.model = a.app, a.store, a.model
        self.messages = a.messages

    async def create(self, body, headers=None, expect=202):
        r = await self.client.post("/v1/tasks", json=body, headers=headers or {})
        assert r.status_code == expect, r.text
        return r.json()

    async def get(self, task_id):
        r = await self.client.get(f"/v1/tasks/{task_id}")
        assert r.status_code == 200, r.text
        return r.json()

    async def done(self, task_id, timeout=20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = await self.get(task_id)
            if "result" in task and await self.store.event_seq(task_id, "status:end"):
                return task
            await asyncio.sleep(0.05)
        raise AssertionError("the task didn't finish")


@asynccontextmanager
async def served(tmp_path, replies=(), *, spec_changes=None, db="sqlite", **kw):
    kw.setdefault("webhook_secret", "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")
    async with agent(tmp_path, list(replies), spec_changes=spec_changes, db=db, **kw) as a:
        a.app.state.durable.webhook_resolver = lambda host: [PUBLIC]
        port = H.free_port()
        server = uvicorn.Server(
            uvicorn.Config(a.app, host="127.0.0.1", port=port, lifespan="off", log_level="error")
        )
        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        try:
            async with httpx2.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", headers=AUTH, timeout=20
            ) as client:
                yield Served(a, client)
        finally:
            server.should_exit = True
            await serving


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


@DBS
async def test_start_poll_result(tmp_path, db):
    report = "# Report\n\nShop 0 is fairest."
    async with served(tmp_path, [search("shop 0"), finish(report)], db=db) as s:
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


async def test_unknown_task_404(tmp_path):
    async with served(tmp_path) as s:
        for method, path in (
            ("GET", "/v1/tasks/task_nope"),
            ("GET", "/v1/tasks/task_nope/items"),
            ("GET", "/v1/tasks/task_nope/events"),
            ("POST", "/v1/tasks/task_nope/cancel"),
        ):
            r = await s.client.request(method, path)
            assert r.status_code == 404
            assert r.json() == {"detail": s.messages.TASK_NOT_FOUND}


async def test_list_pages(tmp_path):
    async with served(tmp_path, [finish()] * 3) as s:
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


async def test_body_is_strict(tmp_path):
    async with served(tmp_path) as s:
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


async def test_batch_body(tmp_path):
    results = [wants(tool_use("finish", {"result": f"r{i}"})) for i in range(2)]
    async with served(tmp_path, results, spec_changes=BATCH) as s:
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


# ---- idempotency, limits, webhooks, the queue


async def test_idempotency_same_and_conflict(tmp_path):
    async with served(tmp_path, [finish()]) as s:
        key = {"Idempotency-Key": "abc"}
        first = await s.create({"input": "q"}, key)
        again = await s.create({"input": "q"}, key, expect=200)
        assert again["id"] == first["id"]
        r = await s.client.post("/v1/tasks", json={"input": "other"}, headers=key)
        assert (r.status_code, r.json()) == (409, {"detail": s.messages.IDEMPOTENCY_CONFLICT})
        assert await s.store.count() == 1


async def test_request_limits_can_only_lower(tmp_path):
    async with served(tmp_path, [finish()] * 3) as s:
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


async def test_webhook_url_checked(tmp_path):
    async with served(tmp_path, [finish()]) as s:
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
        s.app.state.durable.webhook_resolver = lambda host: ["10.0.0.5"]
        r = await s.client.post(
            "/v1/tasks", json={"input": "q", "webhook_url": "https://hooks.example.com/x"}
        )
        assert (r.status_code, r.json()) == (400, {"detail": m.BAD_WEBHOOK_URL})
        s.app.state.durable.webhook_resolver = lambda host: [PUBLIC]
        await s.create({"input": "q", "webhook_url": "https://hooks.example.com/x"})


async def test_queue_full_429(tmp_path):
    slow = [{**finish(), "delay": 2}] * 3
    async with served(tmp_path, slow, spec_changes={"task": {"concurrency": 1}}) as s:
        s.app.state.queue_cap = 2
        await s.create({"input": "a"})
        await s.create({"input": "b"})
        r = await s.client.post("/v1/tasks", json={"input": "c"})
        assert (r.status_code, r.json()) == (429, {"detail": s.messages.TOO_MANY_QUEUED})


async def test_draining_503(tmp_path):
    async with served(tmp_path) as s:
        s.a.durable.draining = True
        r = await s.client.post("/v1/tasks", json={"input": "a"})
        assert (r.status_code, r.json()) == (503, {"detail": s.messages.DRAINING})
        s.a.durable.draining = False


# ---- cancel


async def test_cancel_queued_never_starts(tmp_path):
    first = [search("q"), {**finish(), "delay": 1.0}]
    async with served(tmp_path, first, spec_changes={"task": {"concurrency": 1}}) as s:
        one = await s.create({"input": "one"})
        two = await s.create({"input": "two"})
        r = await s.client.post(f"/v1/tasks/{two['id']}/cancel")
        assert r.status_code == 200
        assert r.json()["status"] == "cancelled" and r.json()["error"] == s.messages.CANCELLED
        assert (await s.done(one["id"]))["status"] == "succeeded"
        await asyncio.sleep(1.0)  # the queue had time to hand it out
        after = await s.get(two["id"])
        assert after["status"] == "cancelled" and after["started_at"] is None
        events = await s.store.events_after(two["id"], 0)
        assert [(e.type, e.data["status"]) for e in events] == [("status", "cancelled")]
        assert len(s.model.requests) == 2  # the second task never asked the model
        again = await s.client.post(f"/v1/tasks/{two['id']}/cancel")
        assert again.status_code == 200 and again.json()["status"] == "cancelled"


async def test_cancel_running_research(tmp_path):
    replies = [search("q"), {**search("r"), "delay": 5}]
    async with served(tmp_path, replies) as s:
        task = await s.create({"input": "q"})
        while not s.a.gateway.requests:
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


async def test_cancel_queued_batch_skips_items(tmp_path):
    spec = {"task": {"shape": "batch", "concurrency": 1}}
    slow = [{**wants(tool_use("finish", {"result": "r"})), "delay": 1.0}]
    async with served(tmp_path, slow, spec_changes=spec) as s:
        one = await s.create({"items": ["a"]})
        two = await s.create({"items": ["x", "y"]})
        await s.client.post(f"/v1/tasks/{two['id']}/cancel")
        assert (await s.done(one["id"]))["status"] == "succeeded"
        done = await s.done(two["id"])
        assert done["status"] == "cancelled"
        assert done["result"] == {"items": 2, "succeeded": 0, "failed": [], "skipped": 2}


# ---- events


async def test_events_stream_and_resume(tmp_path):
    replies = [search("a"), search("b"), search("c"), {**finish(), "delay": 0.5}]
    async with served(tmp_path, replies) as s:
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


async def test_events_hide_markers_and_keep_alive(tmp_path):
    async with served(tmp_path) as s:
        s.app.state.keepalive_s, s.app.state.poll_s = 0.1, 0.05
        task, _ = await s.store.create(
            input="q",
            items=None,
            instruction=None,
            limits={},
            webhook_url=None,
            idempotency_key=None,
            plan_snapshot={"shape": "research"},
        )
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


def test_events_resume_across_kill(tmp_path):
    """connect, kill -9, restart, reconnect with the last id: no gaps."""

    async def body():
        fake = H._conftest().FakeModel()
        with (
            H.FakeModelServer(fake) as model_url,
            H.AgentProcess.build(tmp_path, model_url=model_url) as proc,
        ):
            proc.start()
            r = proc.request("POST", "/_test/tasks", json={"input": {"steps": 6, "delay": 0.4}})
            task_id = r.json()["task_id"]
            headers = {"Authorization": f"Bearer {H.AGENT_KEY}"}
            async with httpx2.AsyncClient(base_url=proc.url, headers=headers, timeout=20) as client:
                head, _ = await read_events(client, task_id, count=2)
            proc.kill_9()
            proc.restart()
            async with httpx2.AsyncClient(base_url=proc.url, headers=headers, timeout=20) as client:
                tail, _ = await read_events(client, task_id, count=3, last_id=ids(head)[-1])
            seen = ids(head) + ids(tail)
            assert seen == list(range(1, len(seen) + 1))

    asyncio.run(body())


async def _bare_task(store, shape="research"):
    task, _ = await store.create(
        input="q" if shape == "research" else None,
        items=None if shape == "research" else ["x", "y"],
        instruction=None,
        limits={},
        webhook_url=None,
        idempotency_key=None,
        plan_snapshot={"shape": shape},
    )
    return task


async def test_events_close_when_the_final_event_is_missing(tmp_path):
    """A stop between a terminal status and its event: the stream still ends."""
    async with served(tmp_path) as s:
        s.app.state.poll_s = 0.05
        task = await _bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})
        await s.store.set_status(task.id, "succeeded", result="r")
        events, closed = await read_events(s.client, task.id, timeout=5)
        assert closed and ids(events) == [1]


async def test_cancel_again_writes_what_a_stop_left_out(tmp_path):
    async with served(tmp_path, spec_changes=BATCH) as s:
        task = await _bare_task(s.store, "batch")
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


def test_sigterm_with_a_stream_open_stops_in_time_and_resumes(tmp_path):
    """SIGTERM while an SSE client is connected: the stream ends, the agent stops within
    its grace period, and after the restart the client resumes with Last-Event-ID."""

    async def body():
        fake = H._conftest().FakeModel()
        with (
            H.FakeModelServer(fake) as model_url,
            H.AgentProcess.build(tmp_path, model_url=model_url) as proc,
        ):
            proc.start()
            r = proc.request("POST", "/_test/tasks", json={"input": {"steps": 40, "delay": 0.4}})
            task_id = r.json()["task_id"]
            headers = {"Authorization": f"Bearer {H.AGENT_KEY}"}
            async with httpx2.AsyncClient(base_url=proc.url, headers=headers, timeout=30) as c:
                reading = asyncio.create_task(read_events(c, task_id, timeout=30))
                while not proc.request("GET", f"/_test/tasks/{task_id}").json()["events"]:
                    await asyncio.sleep(0.05)
                await asyncio.sleep(1.2)  # the stream's polls have sent the first events
                started = time.monotonic()
                await asyncio.to_thread(proc.stop, 15)  # SIGTERM; SIGKILL after 15 s
                assert time.monotonic() - started < 10
                head, closed = await reading
            assert closed and ids(head)
            assert "DBOS successfully shut down" in proc.log()
            proc.restart()
            async with httpx2.AsyncClient(base_url=proc.url, headers=headers, timeout=30) as c:
                tail, _ = await read_events(c, task_id, count=1, last_id=ids(head)[-1])
            seen = ids(head) + ids(tail)
            assert seen == list(range(1, len(seen) + 1))

    asyncio.run(body())


# ---- the rest


async def test_runs_endpoint_refuses(tmp_path):
    async with served(tmp_path) as s:
        r = await s.client.post("/v1/runs", json={"input": "hi"})
        assert (r.status_code, r.json()) == (400, {"detail": s.messages.USE_TASKS})


async def test_auth_required(tmp_path):
    async with served(tmp_path) as s:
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


async def test_startup_starts_queued_tasks_never_enqueued(tmp_path):
    """R10: a crash between the row's insert and its enqueue leaves a queued task with no
    workflow; the next start runs it."""
    snapshot = {}

    def before_start(pkg):
        snapshot["pkg"] = pkg

    async with served(tmp_path, [finish()], before_start=before_start) as s:
        task, _ = await s.store.create(
            input="q",
            items=None,
            instruction=None,
            limits={},
            webhook_url=None,
            idempotency_key=None,
            plan_snapshot=s.a.settings.plan_snapshot(s.a.settings.task.limits),
        )
        api = importlib.import_module(f"{snapshot['pkg']}.tasks_api")
        assert await api.start_orphans(s.store, s.a.durable, s.a.settings) == 1
        assert await api.start_orphans(s.store, s.a.durable, s.a.settings) == 0
        assert (await s.done(task.id))["status"] == "succeeded"
        wid = (await s.store.get(task.id)).workflow_id
        assert await s.a.durable.start(task.id, "research_task") == wid  # never twice


async def test_startup_interrupts_an_expired_orphan(tmp_path):
    from datetime import UTC, datetime, timedelta

    pkgs = {}
    async with served(tmp_path, before_start=lambda pkg: pkgs.update(pkg=pkg)) as s:
        task = await _bare_task(s.store)
        api = importlib.import_module(f"{pkgs['pkg']}.tasks_api")
        later = datetime.now(UTC) + timedelta(hours=25)
        s.a.durable.now = lambda: later
        assert await api.start_orphans(s.store, s.a.durable, s.a.settings) == 0
        t = await s.store.get(task.id)
        assert t.status == "interrupted" and t.error == s.messages.EXPIRED and not t.workflow_id
        assert await s.store.event_seq(task.id, "status:end")


@pytest.mark.parametrize("path", ["/v1/tasks", "/health"])
async def test_health_and_routes_exist(tmp_path, path):
    async with served(tmp_path) as s:
        r = await s.client.get(path)
        assert r.status_code == 200
