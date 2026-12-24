"""Task workflows on Zerolag's DBOS: a port of `templates/task/tests/test_durable.py` where it
isn't container-specific. Restarts are DBOS shut down and launched again in-process; the
template's forks onto a newer build are gone (an older `APP_VERSION` ends `interrupted`)."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from dbos import DBOS

from agents.task.conftest import (
    cancel_everything,
    finished,
    make_project,
    new_task,
    steps_of,
    store_for,
    wait_for,
)
from agents.task.durable_support import PROBE
from zerolag.agents.task import durable, messages
from zerolag.assistant import runtime as jobs

NOOP = "agents.task.noop_task"
BATCH = "agents.task.probe_batch_task"
HOOK = "https://hooks.example.com/hook"


def _events_ok(steps: list[int], n: int = 5) -> None:
    """Every step once, except at most one repeat of the step that was cut short."""
    assert sorted(set(steps)) == list(range(n)), steps
    repeats = [s for s in set(steps) if steps.count(s) > 1]
    assert len(steps) - n <= 1 and len(repeats) <= 1, steps
    assert steps.count(0) == steps.count(1) == 1, steps  # finished steps not run again


async def _store(app):
    project_id, _ = await make_project(app)
    return store_for(app, project_id)


async def _start(app, store, task_id: str, name: str = NOOP) -> str:
    return await durable.start(app, await durable.task_ctx(app, task_id), task_id, name)


async def _status(wid: str) -> str | None:
    s = await DBOS.get_workflow_status_async(wid)
    return s.status if s else None


# ---- registration


def test_names_are_prefixed_and_registered_with_the_runtime():
    assert NOOP in jobs._WORKFLOWS and "agents.task.noop_step" in jobs._EXTRA_STEPS


def test_a_duplicate_name_from_another_function_is_refused():
    async def noop_task(task_id):
        return task_id

    noop_task.__module__ = "somewhere_else"
    with pytest.raises(ValueError, match="noop_task"):
        durable.workflow(noop_task)

    async def noop_step(task_id, i):
        return i

    noop_step.__module__ = "somewhere_else"
    with pytest.raises(ValueError, match="noop_step"):
        durable.step(noop_step)


def test_shape_workflows_are_the_names_the_decorators_register():
    """Admission starts these names: they are what `@workflow` registers for the template's
    `research_task`, `batch_task` and `deliver_webhook` (not registered here: the real ones
    are)."""

    async def research_task(task_id):
        return task_id

    async def batch_task(task_id):
        return task_id

    async def deliver_webhook(task_id, event):
        return event

    assert durable.SHAPE_WORKFLOWS == {
        "research": durable.workflow_name(research_task),
        "batch": durable.workflow_name(batch_task),
    }
    assert durable.SHAPE_WORKFLOWS == {
        "research": "agents.task.research_task",
        "batch": "agents.task.batch_task",
    }
    assert durable.WEBHOOK_WORKFLOW == durable.workflow_name(deliver_webhook)


def test_current_attempt_outside_a_step_is_one():
    assert durable.current_attempt() == 1


async def test_a_step_outside_a_workflow_just_runs(running):
    from agents.task.durable_support import double

    assert await double(4) == 8  # DBOS is running, but this isn't inside a workflow
    await jobs.shutdown()
    assert await double(5) == 10  # not launched at all


# ---- running


async def test_a_task_runs_on_zerolags_dbos(running):
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 3, "delay": 0})
    wid = await _start(app, store, task.id)
    assert wid == task.id
    done = await finished(store, task.id)
    assert done.status == "succeeded"
    assert done.workflow_id == wid and done.app_version == jobs.APP_VERSION
    events = await store.events_after(task.id, 0)
    assert [e.data for e in events] == [{"step": i, "attempt": 1} for i in range(3)]
    assert await _start(app, store, task.id) == wid  # started already: never a second run


async def test_task_ctx_resolves_the_task(running):
    app = running
    store = await _store(app)
    task = await new_task(store, None)
    ctx = await durable.task_ctx(app, task.id)
    assert ctx.scope == store.scope and ctx.task_id == task.id
    assert ctx.build_id is None and ctx.config is None and ctx.model_token is None
    assert (await ctx.store.get(task.id)).id == task.id
    with pytest.raises(LookupError):
        await durable.task_ctx(app, "task_missing")


async def test_task_resumes_after_relaunch(running):
    """Review Focus 1: DBOS stops mid-step and starts again in the same process; the task
    carries on from its first unfinished step and no finished step runs again."""
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 5, "delay": 0.3})
    wid = await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 3))  # step 2 is running
    await jobs.shutdown()
    assert (await store.get(task.id)).status == "running"
    await jobs.launch(app)
    report = await durable.recover(app)
    assert report.resumed == 1
    done = await finished(store, task.id)
    assert done.status == "succeeded" and done.workflow_id == wid
    _events_ok(await steps_of(store, task.id))
    seqs = [e.seq for e in await store.events_after(task.id, 0)]
    assert seqs == list(range(1, len(seqs) + 1))  # gapless


async def _at_least(store, task_id, n):
    return len(await steps_of(store, task_id)) >= n


async def test_restart_task_forks_from_first_unfinished_step(running):
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 5, "delay": 0.3})
    old = await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 3))  # step 2 is running
    assert await durable.restart_task(app, task.id) is True
    await wait_for(lambda: _is(old, "CANCELLED"))  # once the step in flight has ended
    done = await finished(store, task.id)
    assert done.status == "succeeded"
    assert done.workflow_id == f"{task.id}@r1" and done.app_version == jobs.APP_VERSION
    assert await steps_of(store, task.id) == [0, 1, 2, 3, 4]  # the step in flight once too
    assert await durable.restart_task(app, task.id) is False  # it has ended


async def test_restart_waits_for_a_long_step_and_never_runs_it_twice(running):
    """A step running when the restart is asked for finishes and is recorded before the fork,
    however long it takes (here longer than restart_task takes to return)."""
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 3, "delay": 1.5})
    old = await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))  # step 0 is running
    t0 = asyncio.get_running_loop().time()
    assert await durable.restart_task(app, task.id) is True
    assert asyncio.get_running_loop().time() - t0 < 1.0  # returned while the step runs
    assert await durable.restart_task(app, task.id) is True  # under way already
    assert await _status(old) == "PENDING"  # not cancelled while the step is in flight
    done = await finished(store, task.id)
    assert done.status == "succeeded" and done.workflow_id == f"{task.id}@r1"
    assert await steps_of(store, task.id) == [0, 1, 2]
    recorded = [s["function_name"] for s in await DBOS.list_workflow_steps_async(old)]
    assert "agents.task.noop_step" in recorded  # step 0 was recorded on the old workflow


async def test_restart_task_twice_and_a_cut_short_restart_is_finished_by_recover(running):
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 6, "delay": 0.3})
    await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 3))
    assert await durable.restart_task(app, task.id)
    await wait_for(lambda: _at_least(store, task.id, 5))
    # a restart that stopped after cancelling, before forking
    await DBOS.cancel_workflow_async(f"{task.id}@r1")
    report = await durable.recover(app)
    assert report.restarted == 1
    done = await finished(store, task.id)
    assert done.status == "succeeded" and done.workflow_id == f"{task.id}@r2"
    steps = await steps_of(store, task.id)
    assert sorted(set(steps)) == list(range(6)) and len(steps) <= 6 + 2, steps
    assert steps.count(0) == steps.count(1) == 1, steps  # each restart re-ran one at most


async def test_restart_a_batch_reattaches_to_its_items(running):
    app = running
    store = await _store(app)
    task = await new_task(store, {"window": 2, "delay": 0.3}, items=list(range(5)))
    await _start(app, store, task.id, BATCH)

    async def two_done():
        return (await store.item_counts(task.id)).get("succeeded", 0) >= 2

    await wait_for(two_done)
    assert await durable.restart_task(app, task.id)
    done = await finished(store, task.id)
    assert done.status == "succeeded"
    assert (await store.item_counts(task.id)) == {"succeeded": 5}
    # every item ran once: finished ones never again, and the ones in flight finished
    # (DBOS doesn't interrupt a step) before their items were resumed
    assert PROBE.item_runs == {f"{task.id}:{i}": 1 for i in range(5)}, PROBE.item_runs


async def test_cancel_is_idempotent(running):
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 20, "delay": 0.1})
    wid = await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))
    await durable.cancel(app, task.id)
    await durable.cancel(app, task.id)
    await wait_for(lambda: _is(wid, "CANCELLED"))
    await durable.cancel(app, (await new_task(store, None)).id)  # never started


async def test_cancel_after_a_restart_cancels_the_items(running):
    """After a restart the items resumed are children of the first workflow, not of the fork
    the task now names: cancel finds them by their ids and cancels them too. (Here an item
    waits that the task's current workflow isn't the parent of.)"""
    from dbos import SetWorkflowID

    app = running
    store = await _store(app)
    task = await new_task(store, {"delay": 30}, items=[0])
    await store.set_workflow(task.id, f"{task.id}@r1", jobs.APP_VERSION)
    with SetWorkflowID(f"{task.id}:item0"):
        await DBOS.start_workflow_async(jobs.live("agents.task.probe_batch_item"), task.id, 0)
    await wait_for(lambda: _is(f"{task.id}:item0", "PENDING"))
    await durable.cancel(app, task.id)
    assert await _status(f"{task.id}:item0") == "CANCELLED"


async def test_an_ended_task_is_never_started(running):
    """Cancelled between admission's choice and its start: no workflow, no slot."""
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 1})
    ctx = await durable.task_ctx(app, task.id)
    await store.set_status(task.id, "cancelled", error=messages.CANCELLED)
    assert await durable.start(app, ctx, task.id, NOOP) == ""
    assert (await store.get(task.id)).workflow_id is None
    assert await _status(task.id) is None


async def _is(wid, status):
    return await _status(wid) == status


async def test_expired_task_interrupted_on_recover(running, monkeypatch):
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 50, "delay": 0.1})
    wid = await _start(app, store, task.id)
    queued = await new_task(store, None)  # never started: expires too
    later = datetime.now(UTC) + timedelta(hours=25)
    monkeypatch.setattr(durable, "_now", lambda: later)
    report = await durable.recover(app)
    assert report.interrupted == 2
    for t in (task, queued):
        got = await store.get(t.id)
        assert got.status == "interrupted" and got.error == messages.EXPIRED
        events = await store.events_after(t.id, 0)
        assert (events[-1].key, events[-1].data) == (
            "status:end",
            {"status": "interrupted", "error": messages.EXPIRED},
        )
    await wait_for(lambda: _is(wid, "CANCELLED"))


async def test_errored_workflow_ends_failed(running, monkeypatch):
    app = running
    monkeypatch.setattr(durable, "WEBHOOK_WORKFLOW", "agents.task.fake_webhook")
    store = await _store(app)
    task = await new_task(store, {"steps": 3, "fail_at": 1}, webhook_url=HOOK)
    wid = await _start(app, store, task.id)
    await wait_for(lambda: _is(wid, "ERROR"))
    assert (await store.get(task.id)).status == "running"
    report = await durable.recover(app)
    assert report.failed == 1
    done = await store.get(task.id)
    assert done.status == "failed" and done.error == messages.UNEXPECTED
    events = await store.events_after(task.id, 0)
    assert (events[-1].key, events[-1].data["status"]) == ("status:end", "failed")
    await wait_for(lambda: store.deliveries(task.id))  # its webhook was started
    assert (await durable.recover(app)).failed == 0  # ended once


async def test_old_app_version_ends_interrupted(running, monkeypatch):
    app = running
    await jobs.shutdown()
    monkeypatch.setattr(jobs, "APP_VERSION", "zerolag-jobs-0")
    await jobs.launch(app)
    store = await _store(app)
    task = await new_task(store, {"steps": 5, "delay": 0.3})
    wid = await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))
    await jobs.shutdown()
    monkeypatch.undo()
    await jobs.launch(app)
    report = await durable.recover(app)
    assert report.interrupted == 1
    got = await store.get(task.id)
    assert got.status == "interrupted" and got.error == messages.INTERRUPTED_UPDATE
    assert await _status(wid) == "CANCELLED"  # no build resumes it
    await asyncio.sleep(0.5)
    assert len(await steps_of(store, task.id)) <= 2  # nothing ran after the update


async def test_webhook_sweep_starts_missing_delivery(running, monkeypatch):
    app = running
    monkeypatch.setattr(durable, "WEBHOOK_WORKFLOW", "agents.task.fake_webhook")
    store = await _store(app)
    lost = await new_task(store, None, webhook_url=HOOK)
    await store.set_status(lost.id, "succeeded")
    plain = await new_task(store, None)
    await store.set_status(plain.id, "succeeded")
    # 40 hours later the ending is outside the retry window: never sent
    late = datetime.now(UTC) + timedelta(hours=40)
    monkeypatch.setattr(durable, "_now", lambda: late)
    assert (await durable.recover(app)).webhooks_started == 0
    monkeypatch.setattr(durable, "_now", lambda: datetime.now(UTC))
    report = await durable.recover(app)
    assert report.webhooks_started == 1
    await wait_for(lambda: store.deliveries(lost.id))
    assert PROBE.webhooks == [(lost.id, "succeeded")]
    assert await store.deliveries(plain.id) == []
    assert (await durable.recover(app)).webhooks_started == 0  # it has a row now


async def test_start_webhook_from_inside_a_step_starts_once(running, monkeypatch):
    app = running
    monkeypatch.setattr(durable, "WEBHOOK_WORKFLOW", "agents.task.fake_webhook")
    store = await _store(app)
    task = await new_task(store, None, webhook_url=HOOK)
    await store.set_status(task.id, "failed")
    ctx = await durable.task_ctx(app, task.id)
    await durable.start_webhook(app, ctx, task.id, "failed")
    await durable.start_webhook(app, ctx, task.id, "failed")
    await wait_for(lambda: store.deliveries(task.id))
    await asyncio.sleep(0.2)
    assert PROBE.webhooks == [(task.id, "failed")]
    assert await _status(f"{task.id}:webhook:failed") == "SUCCESS"


async def test_recover_starts_a_task_whose_workflow_never_started(running, monkeypatch):
    """The workflow id is stored before the workflow starts: a stop in between leaves a
    task that counts as running with no workflow; recover starts it."""
    app = running
    monkeypatch.setitem(durable.SHAPE_WORKFLOWS, "research", NOOP)
    store = await _store(app)
    task = await new_task(store, {"steps": 2, "delay": 0})
    await store.set_workflow(task.id, task.id, jobs.APP_VERSION)
    report = await durable.recover(app)
    assert report.started == 1
    assert (await finished(store, task.id)).status == "succeeded"


async def test_cleanup_helper_leaves_nothing_pending(running):
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 50, "delay": 0.1})
    await _start(app, store, task.id)
    await cancel_everything()
    await wait_for(lambda: _is(task.id, "CANCELLED"))


def _nothing_left_of(task_id: str) -> None:
    """No parked or running workflow of the task here, and no hold."""
    assert not [w for w in durable._running if w.startswith(task_id)], durable._running
    assert task_id not in durable._stopping and task_id not in durable._in_flight
    assert task_id not in durable._restarting


async def test_restart_while_a_window_slot_frees_mid_hold(running):
    """Item 0 ends during the hold (item 1 still runs): the parent starts no new item until
    the fork, so every item runs exactly once and none is lost or left parked."""
    app = running
    store = await _store(app)
    task = await new_task(
        store, {"window": 2, "delays": [0.3, 1.5, 0.1, 0.1, 0.1]}, items=list(range(5))
    )
    await _start(app, store, task.id, BATCH)

    async def both_running():
        return PROBE.items[task.id] == 2

    await wait_for(both_running)
    assert await durable.restart_task(app, task.id)

    async def item0_done():
        return (await store.item_counts(task.id)).get("succeeded", 0) >= 1

    await wait_for(item0_done)
    await asyncio.sleep(0.3)
    assert PROBE.item_runs[f"{task.id}:2"] == 0  # no new item started during the hold
    done = await finished(store, task.id)
    assert done.status == "succeeded" and done.workflow_id == f"{task.id}@r1"
    assert (await store.item_counts(task.id)) == {"succeeded": 5}
    assert PROBE.item_runs == {f"{task.id}:{i}": 1 for i in range(5)}, PROBE.item_runs
    _nothing_left_of(task.id)


async def test_a_task_cancelled_during_the_hold_is_not_run_again(running):
    app = running
    store = await _store(app)
    task = await new_task(store, {"steps": 5, "delay": 1.0})
    old = await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))  # step 0 is running
    assert await durable.restart_task(app, task.id)
    # the person cancels: the final status first, then the workflow
    await store.set_status(task.id, "cancelled")
    await durable.cancel(app, task.id)
    await wait_for(lambda: _not_restarting(task.id))
    await asyncio.sleep(0.5)
    assert await steps_of(store, task.id) == [0]
    assert (await store.get(task.id)).status == "cancelled"
    assert await _status(old) == "CANCELLED"
    assert await _status(f"{task.id}@r1") is None  # never forked
    _nothing_left_of(task.id)


async def _not_restarting(task_id):
    return task_id not in durable._restarting


async def test_a_restart_whose_fork_fails_is_tried_again(running, monkeypatch):
    app = running
    monkeypatch.setattr(durable, "RESTART_RETRY_S", (0.01, 0.01, 0.01))
    real = durable._first_unfinished_step
    calls = []

    async def flaky(*args):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the system database blinked")
        return await real(*args)

    monkeypatch.setattr(durable, "_first_unfinished_step", flaky)
    store = await _store(app)
    task = await new_task(store, {"steps": 3, "delay": 0.3})
    await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))
    assert await durable.restart_task(app, task.id)
    done = await finished(store, task.id)
    assert done.status == "succeeded" and done.workflow_id == f"{task.id}@r1"
    assert len(calls) == 2 and await steps_of(store, task.id) == [0, 1, 2]


async def test_a_restart_that_keeps_failing_leaves_a_note_and_recover_finishes_it(
    running, monkeypatch
):
    app = running
    monkeypatch.setattr(durable, "RESTART_RETRY_S", (0.01, 0.01))
    real = durable._first_unfinished_step

    async def broken(*args):
        raise RuntimeError("down")

    monkeypatch.setattr(durable, "_first_unfinished_step", broken)
    store = await _store(app)
    task = await new_task(store, {"steps": 3, "delay": 0.3})
    old = await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))
    assert await durable.restart_task(app, task.id)
    await wait_for(lambda: _not_restarting(task.id))
    events = await store.events_after(task.id, 0)
    assert [e.data for e in events if e.key == f"restart:{old}"] == [
        {"text": messages.RESTART_FAILED, "sources": []}
    ]
    assert await _status(old) == "CANCELLED"
    monkeypatch.setattr(durable, "_first_unfinished_step", real)
    assert (await durable.recover(app)).restarted == 1  # the next start finishes it
    done = await finished(store, task.id)
    assert done.status == "succeeded" and done.workflow_id == f"{task.id}@r1"
    assert await steps_of(store, task.id) == [0, 1, 2]


async def test_a_retry_after_a_fork_that_half_finished_never_cuts_the_fork(running, monkeypatch):
    """The fork exists (and its items are resumed) when storing it fails once: the retry
    doesn't stop the fork or its items; it only stores it. Nothing runs twice."""
    from zerolag.agents.task.store import TaskStore

    app = running
    monkeypatch.setattr(durable, "RESTART_RETRY_S", (0.3, 0.3))
    real = TaskStore.set_workflow
    failures = []

    async def once(self, task_id, workflow_id, version):
        if workflow_id.endswith("@r1") and not failures:
            failures.append(workflow_id)
            await asyncio.sleep(1.5)  # time for the fork and its items to get going
            raise RuntimeError("the database blinked")
        return await real(self, task_id, workflow_id, version)

    monkeypatch.setattr(TaskStore, "set_workflow", once)
    store = await _store(app)
    task = await new_task(
        store, {"window": 2, "delays": [0.4, 0.4, 1.0, 1.0, 1.0]}, items=list(range(5))
    )
    await _start(app, store, task.id, BATCH)

    async def both_running():
        return PROBE.items[task.id] == 2

    await wait_for(both_running)
    assert await durable.restart_task(app, task.id)
    done = await finished(store, task.id)
    assert failures == [f"{task.id}@r1"]  # it failed once, after the fork
    assert done.status == "succeeded" and done.workflow_id == f"{task.id}@r1"
    assert await _status(f"{task.id}@r1") == "SUCCESS"
    assert PROBE.item_runs == {f"{task.id}:{i}": 1 for i in range(5)}, PROBE.item_runs
    _nothing_left_of(task.id)


async def test_a_cancel_landing_between_the_check_and_the_fork_stops_the_fork(running, monkeypatch):
    from zerolag.agents.task.store import TaskStore

    app = running
    real = TaskStore.set_workflow
    store = await _store(app)

    async def cancelled_meanwhile(self, task_id, workflow_id, version):
        if workflow_id.endswith("@r1"):
            await store.set_status(task_id, "cancelled")  # the person's cancel lands here
            await durable.cancel(app, task_id)
        return await real(self, task_id, workflow_id, version)

    monkeypatch.setattr(TaskStore, "set_workflow", cancelled_meanwhile)
    task = await new_task(store, {"steps": 4, "delay": 0.4})
    await _start(app, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))
    assert await durable.restart_task(app, task.id)
    await wait_for(lambda: _not_restarting(task.id))
    await wait_for(lambda: _is(f"{task.id}@r1", "CANCELLED"))
    await asyncio.sleep(0.6)
    assert await steps_of(store, task.id) == [0]  # nothing ran for the ended task
    assert (await store.get(task.id)).status == "cancelled"
    _nothing_left_of(task.id)
