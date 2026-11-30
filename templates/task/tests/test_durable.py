"""The durable facade: start, recover (resume, fork, interrupt, expire), graceful stop.

In-process tests drive `Durable` directly on SQLite. The kill tests run the rendered agent
as a real process (tests/durability/harness.py) and `kill -9` it mid-step.
"""

import asyncio
import importlib
import importlib.util
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from dbos import DBOS

HERE = Path(__file__).resolve().parent
POSTGRES_URL = os.environ.get("ZEROLAG_TEST_POSTGRES_URL")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
HOOK = "https://hooks.example.com/hook"


class Hooks:
    """A receiver that answers `statuses` in turn (then the last one), and what it saw."""

    def __init__(self, *statuses):
        import httpx

        self.statuses, self.seen, self.n = list(statuses), [], 0
        self.factory = lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(self._handle), trust_env=False
        )

    def _handle(self, request):
        import httpx

        self.seen.append(request)
        status = self.statuses[min(self.n, len(self.statuses) - 1)]
        self.n += 1
        return httpx.Response(status)


H = _load("task_durability_harness", HERE / "durability" / "harness.py")
_c = _load("templates_conftest_durable", HERE.parents[1] / "conftest.py")


# ---- in-process


class Facade:
    def __init__(self, tmp_path: Path) -> None:
        self.package = H.render_task_package(tmp_path / "pkg")
        main = _c.import_main(self.package)
        self.pkg = main.__name__.rpartition(".")[0]
        self.main = main
        importlib.import_module(f"{self.pkg}._testing_workflows")
        self.durable_mod = importlib.import_module(f"{self.pkg}.durable")
        self.taskstore = importlib.import_module(f"{self.pkg}.taskstore")
        self.messages = importlib.import_module(f"{self.pkg}.messages")

    def settings(self, webhook_secret="", **spec_changes):
        spec = yaml.safe_load((self.package / "agent.yaml").read_text())
        for key, value in spec_changes.items():
            if key == "shape":
                spec["task"]["shape"] = value
            else:
                spec[key] = value
        return self.main.Settings(
            agent_api_key="k",
            model_api_key="k",
            root=self.package,
            spec=spec,
            webhook_secret=webhook_secret,
        )

    @asynccontextmanager
    async def running(self, now=None, hooks=None, **spec_changes):
        settings = self.settings(webhook_secret=SECRET, **spec_changes)
        store = self.taskstore.TaskStore(settings.database_url)
        await store.start()
        kwargs = {"now": now} if now else {}
        durable = self.durable_mod.Durable(settings, store, **kwargs)
        durable.webhook_resolver = lambda host: ["93.184.216.34"]
        durable.webhook_client = hooks.factory if hooks else None
        await durable.launch()
        try:
            yield durable
        finally:
            if not durable.draining:
                await durable.shutdown(0)
            await store.stop()


async def new_task(durable, input):
    task, _ = await durable.store.create(
        input=input,
        items=None,
        instruction=None,
        limits={},
        webhook_url=None,
        idempotency_key=None,
        plan_snapshot={"shape": durable.settings.task.shape},
    )
    return task


async def wait_for(check, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := await check():
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def finished(store, task_id):
    async def check():
        task = await store.get(task_id)
        return task if task.status in ("succeeded", "interrupted", "failed") else None

    return await wait_for(check)


async def steps_of(store, task_id):
    return [e.data["step"] for e in await store.events_after(task_id, 0)]


async def test_noop_workflow_runs(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, {"steps": 3, "delay": 0})
        wid = await d.start(task.id, "noop_task")
        done = await finished(d.store, task.id)
        assert done.status == "succeeded"
        assert done.workflow_id == wid and done.app_version == "task@1.0+local"
        events = await d.store.events_after(task.id, 0)
        assert [e.data for e in events] == [{"step": i, "attempt": 1} for i in range(3)]


async def test_one_dbos_per_process(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        other = f.durable_mod.Durable(d.settings, d.store)
        with pytest.raises(RuntimeError):
            await other.launch()


async def test_start_uses_a_queue_with_the_agent_concurrency(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        tasks = [await new_task(d, {"steps": 2, "delay": 0.4}) for _ in range(5)]
        for t in tasks:
            await d.start(t.id, "noop_task")
        peak = 0
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            statuses = [(await d.store.get(t.id)).status for t in tasks]
            peak = max(peak, statuses.count("running"))
            if statuses.count("succeeded") == 5:
                break
            await asyncio.sleep(0.05)
        assert statuses.count("succeeded") == 5
        assert 1 <= peak <= d.settings.task.concurrency == 3


async def test_draining_refuses_start(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, {"steps": 1, "delay": 0})
        await d.shutdown(0)
        assert d.draining
        with pytest.raises(f.durable_mod.Draining) as e:
            await d.start(task.id, "noop_task")
        assert str(e.value) == f.messages.DRAINING


async def test_graceful_stop_lets_the_running_step_finish(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, {"steps": 4, "delay": 0.5})
        await d.start(task.id, "noop_task")
        await wait_for(lambda: steps_of(d.store, task.id))  # step 0 is running
        await d.shutdown(5)  # waits for step 0; starts no other step
        assert await steps_of(d.store, task.id) == [0]
    async with f.running() as d:  # same version: DBOS resumes it
        done = await finished(d.store, task.id)
        assert done.status == "succeeded"
        assert await steps_of(d.store, task.id) == [0, 1, 2, 3]  # step 0 not run again


async def test_cancel_is_idempotent(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, {"steps": 20, "delay": 0.1})
        wid = await d.start(task.id, "noop_task")
        await wait_for(lambda: steps_of(d.store, task.id))
        await d.cancel(task.id)
        await d.cancel(task.id)

        async def cancelled():
            return (await DBOS.get_workflow_status_async(wid)).status == "CANCELLED"

        await wait_for(cancelled)
        await d.cancel((await new_task(d, None)).id)  # never started: nothing to cancel


async def test_recover_counts_and_forks_in_process(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, {"steps": 4, "delay": 0.3})
        old = await d.start(task.id, "noop_task")
        await wait_for(lambda: steps_of(d.store, task.id))
        await d.shutdown(5)
    async with f.running(build="v2") as d:
        report = await d.recover()
        assert report == f.durable_mod.RecoverReport(resumed=0, forked=1, interrupted=0)
        done = await finished(d.store, task.id)
        assert done.status == "succeeded"
        assert done.workflow_id != old and done.app_version == "task@1.0+v2"
        assert await steps_of(d.store, task.id) == [0, 1, 2, 3]


async def test_recover_cut_short_after_the_fork_is_finished_next_time(tmp_path):
    """A recover that stops after forking (before cancelling the old workflow and storing
    the fork) is finished by the next one: the fork is adopted, nothing runs twice."""
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, {"steps": 4, "delay": 0.3})
        old = await d.start(task.id, "noop_task")
        await wait_for(lambda: steps_of(d.store, task.id))
        await d.shutdown(5)
    async with f.running(build="v2") as d:
        real_cancel = DBOS.cancel_workflow_async

        async def crash(*args, **kwargs):
            raise RuntimeError("stopped mid-recover")

        DBOS.cancel_workflow_async = crash
        try:
            with pytest.raises(RuntimeError):
                await d.recover()
        finally:
            DBOS.cancel_workflow_async = real_cancel
        assert (await d.store.get(task.id)).workflow_id == old  # the fork isn't stored yet
        report = await d.recover()
        assert report.forked == 1
        assert (await DBOS.get_workflow_status_async(old)).status == "CANCELLED"
        done = await finished(d.store, task.id)
        assert done.status == "succeeded" and done.workflow_id == f"{task.id}@task@1.0+v2"
        assert await steps_of(d.store, task.id) == [0, 1, 2, 3]


async def test_recover_forks_an_old_workflow_cancelled_without_a_fork(tmp_path):
    """An older recover cancelled first and stopped before forking: the next one still
    forks it, so the task resumes."""
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, {"steps": 4, "delay": 0.3})
        old = await d.start(task.id, "noop_task")
        await wait_for(lambda: steps_of(d.store, task.id))
        await d.shutdown(5)
    async with f.running(build="v2") as d:
        await DBOS.cancel_workflow_async(old)
        report = await d.recover()
        assert report.forked == 1
        done = await finished(d.store, task.id)
        assert done.status == "succeeded" and done.workflow_id == f"{task.id}@task@1.0+v2"
        assert await steps_of(d.store, task.id) == [0, 1, 2, 3]


async def test_interrupt_again_writes_the_missing_final_event(tmp_path):
    f = Facade(tmp_path)
    async with f.running() as d:
        task = await new_task(d, None)
        # a stop between the status and its event
        await d.store.set_status(task.id, "interrupted", error=f.messages.EXPIRED)
        assert await d.interrupt(task, f.messages.EXPIRED) is False
        events = await d.store.events_after(task.id, 0)
        assert [(e.key, e.data["status"]) for e in events] == [("status:end", "interrupted")]


async def test_recover_writes_the_final_status_event(tmp_path):
    f = Facade(tmp_path)
    later = datetime.now(UTC) + timedelta(hours=25)
    async with f.running(now=lambda: later) as d:
        task = await new_task(d, None)
        await d.recover()
        events = await d.store.events_after(task.id, 0)
        assert [(e.type, e.key, e.data) for e in events] == [
            ("status", "status:end", {"status": "interrupted", "error": f.messages.EXPIRED})
        ]


async def test_expired_interrupts(tmp_path):
    f = Facade(tmp_path)
    later = datetime.now(UTC) + timedelta(hours=25)
    async with f.running(now=lambda: later) as d:
        task = await new_task(d, {"steps": 50, "delay": 0.1})
        wid = await d.start(task.id, "noop_task")
        report = await d.recover()
        assert report.interrupted == 1
        t = await d.store.get(task.id)
        assert t.status == "interrupted" and t.error == f.messages.EXPIRED

        async def cancelled():
            return (await DBOS.get_workflow_status_async(wid)).status == "CANCELLED"

        await wait_for(cancelled)


def test_step_attempt_outside_a_step_is_one(tmp_path):
    f = Facade(tmp_path)
    assert f.durable_mod.step_attempt() == 1


# ---- real processes


def _events_ok(steps, n=5):
    """Every step once, except at most one repeat of the step that was running."""
    assert sorted(set(steps)) == list(range(n)), steps
    repeats = [s for s in set(steps) if steps.count(s) > 1]
    assert len(steps) - n <= 1 and len(repeats) <= 1, steps
    assert steps.count(0) == steps.count(1) == 1, steps  # finished steps not run again


def _wait_task(agent, task_id, status, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = agent.request("GET", f"/_test/tasks/{task_id}").json()
        if task["status"] == status:
            return task
        time.sleep(0.05)
    raise AssertionError(f"task is {task['status']}, not {status}\n{agent.log()[-3000:]}")


def _start_and_kill_after_event_3(agent):
    agent.start()
    task_id = agent.request(
        "POST", "/_test/tasks", json={"workflow": "noop_task", "input": {"steps": 5, "delay": 0.6}}
    ).json()["task_id"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        task = agent.request("GET", f"/_test/tasks/{task_id}").json()
        if len(task["events"]) >= 3:
            break
        time.sleep(0.02)
    agent.kill_9()
    return task_id, task


async def _clean_postgres(url):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url)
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


@pytest.fixture
def model_url():
    with H.FakeModelServer(_c.FakeModel()) as url:
        yield url


@pytest.mark.parametrize(
    "db",
    [
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(not POSTGRES_URL, reason="ZEROLAG_TEST_POSTGRES_URL not set"),
        ),
    ],
)
async def test_kill_and_resume_same_version(tmp_path, model_url, db):
    url = POSTGRES_URL if db == "postgres" else ""
    if url:
        await _clean_postgres(url)
    try:
        with H.AgentProcess.build(tmp_path, model_url=model_url, database_url=url) as agent:
            task_id, before = _start_and_kill_after_event_3(agent)
            assert before["status"] == "running"
            agent.restart()
            task = _wait_task(agent, task_id, "succeeded")
            assert task["workflow_id"] == before["workflow_id"]
            _events_ok([e["data"]["step"] for e in task["events"]])
            assert [e["seq"] for e in task["events"]] == list(range(1, len(task["events"]) + 1))
    finally:
        if url:
            await _clean_postgres(url)


def test_redeploy_forks_onto_new_version(tmp_path, model_url):
    with H.AgentProcess.build(tmp_path, model_url=model_url) as agent:
        task_id, before = _start_and_kill_after_event_3(agent)
        agent.restart(build="v2")
        task = _wait_task(agent, task_id, "succeeded")
        assert task["workflow_id"] != before["workflow_id"]
        assert task["app_version"] == "task@1.0+v2"
        _events_ok([e["data"]["step"] for e in task["events"]])


def test_different_shape_interrupts(tmp_path, model_url):
    with H.AgentProcess.build(tmp_path, model_url=model_url) as agent:
        task_id, _ = _start_and_kill_after_event_3(agent)
        agent.restart(build="v2", spec_edit=lambda s: s["task"].update(shape="batch"))
        task = _wait_task(agent, task_id, "interrupted")
        messages = _load("task_messages", agent.package / "app" / "messages.py")
        assert task["error"] == messages.INTERRUPTED_UPDATE


def test_graceful_sigterm_then_resume(tmp_path, model_url):
    with H.AgentProcess.build(tmp_path, model_url=model_url) as agent:
        agent.start()
        task_id = agent.request(
            "POST", "/_test/tasks", json={"input": {"steps": 3, "delay": 0.5}}
        ).json()["task_id"]
        _wait_task(agent, task_id, "running")
        agent.restart()  # SIGTERM: the running step finishes, then the process exits
        task = _wait_task(agent, task_id, "succeeded")
        assert [e["data"]["step"] for e in task["events"]] == [0, 1, 2]


async def test_fake_model_server_answers(model_url):
    import httpx2

    async with httpx2.AsyncClient() as client:
        r = await client.post(
            f"{model_url}/v1/messages",
            json={"model": "m", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert r.status_code == 200 and r.json()["content"][0]["text"]


def test_a_duplicate_name_from_another_function_is_refused(tmp_path):
    f = Facade(tmp_path)

    async def noop_task(task_id):  # same name as the test workflow, another module
        return task_id

    noop_task.__module__, noop_task.__qualname__ = "somewhere_else", "noop_task"
    with pytest.raises(ValueError, match="noop_task"):
        f.durable_mod.workflow(noop_task)

    async def noop_step(task_id, i):
        return i

    noop_step.__module__, noop_step.__qualname__ = "somewhere_else", "noop_step"
    with pytest.raises(ValueError, match="noop_step"):
        f.durable_mod.step(noop_step)


# ---- webhook deliveries across redeploys


async def ended_task(d, status="succeeded", webhook_url=HOOK):
    task, _ = await d.store.create(
        input=None,
        items=None,
        instruction=None,
        limits={},
        webhook_url=webhook_url,
        idempotency_key=None,
        plan_snapshot={"shape": d.settings.task.shape},
    )
    await d.store.set_status(task.id, status)
    return task


async def test_webhook_delivery_survives_a_redeploy(tmp_path):
    """A delivery waiting between attempts when the agent is rebuilt is forked onto the new
    build: it finishes there, with the same webhook-id and no second 2xx."""
    f = Facade(tmp_path)
    hooks = Hooks(500, 200)
    async with f.running(hooks=hooks) as d:

        async def short(_seconds):
            await DBOS.sleep_async(2)  # durable, but short enough for a test

        d.sleeper = short
        task = await ended_task(d)
        await d.start_webhook(task.id, "succeeded")
        await wait_for(lambda: d.store.deliveries(task.id))
        await d.shutdown(5)
    async with f.running(hooks=hooks, build="v2") as d:
        report = await d.recover()
        assert report.webhooks_forked == 1
        rows = await wait_for(
            lambda: d.store.deliveries(task.id) if hooks.n >= 2 else asyncio.sleep(0.05)
        )
        await asyncio.sleep(0.3)
        rows = await d.store.deliveries(task.id)
        assert [r.status_code for r in rows] == [500, 200]
        assert {r.webhook_id for r in rows} == {f"{task.id}:succeeded"}
        assert [r.headers["webhook-id"] for r in hooks.seen] == [f"{task.id}:succeeded"] * 2
        await d.start_webhook(task.id, "succeeded")  # no second delivery
        await asyncio.sleep(0.3)
        assert hooks.n == 2
        again = await d.recover()  # nothing left to move
        assert again.webhooks_forked == 0


async def test_startup_sweeps_endings_whose_delivery_never_started(tmp_path):
    f = Facade(tmp_path)
    hooks = Hooks(200)
    async with f.running(hooks=hooks) as d:
        lost = await ended_task(d)
        plain = await ended_task(d, webhook_url=None)
        old = await ended_task(d)
    # 40 hours later the ending is outside the retry window: it is never sent
    late = lambda: datetime.now(UTC) + timedelta(hours=40)
    async with f.running(hooks=hooks, now=late) as d:
        assert (await d.recover()).webhooks_started == 0
        assert hooks.n == 0
    async with f.running(hooks=hooks) as d:
        report = await d.recover()
        assert report.webhooks_started == 2  # lost and old (both just ended)
        await wait_for(lambda: d.store.deliveries(lost.id))
        await wait_for(lambda: d.store.deliveries(old.id))
        assert await d.store.deliveries(plain.id) == []
        assert (await d.recover()).webhooks_started == 0  # they have rows now


# ---- a workflow that ended in ERROR


@pytest.mark.parametrize("build", ["local", "v2"])
async def test_recover_ends_a_task_whose_workflow_errored(tmp_path, build):
    """The workflow raised (nothing in it caught the error): the task would stay `running`.
    Recover ends it `failed`, with its final event and its webhook."""
    f = Facade(tmp_path)
    hooks = Hooks(200)
    async with f.running(hooks=hooks) as d:
        task, _ = await d.store.create(
            input={"steps": 3, "fail_at": 1},
            items=None,
            instruction=None,
            limits={},
            webhook_url=HOOK,
            idempotency_key=None,
            plan_snapshot={"shape": d.settings.task.shape},
        )
        wid = await d.start(task.id, "noop_task")

        async def errored():
            return (await DBOS.get_workflow_status_async(wid)).status == "ERROR"

        await wait_for(errored)
        assert (await d.store.get(task.id)).status == "running"
    async with f.running(hooks=hooks, build=build) as d:
        report = await d.recover()
        assert report.failed == 1
        done = await d.store.get(task.id)
        assert done.status == "failed" and done.error == f.messages.UNEXPECTED
        events = await d.store.events_after(task.id, 0)
        assert (events[-1].key, events[-1].data["status"]) == ("status:end", "failed")
        await wait_for(lambda: d.store.deliveries(task.id))
        assert (await d.recover()).failed == 0  # ended once
