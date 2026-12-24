"""The API's stop, for task agents (the template's SIGTERM test, in-process): draining starts
first (new tasks 503, event streams end), steps already running get the grace period to
finish and no new one starts, then DBOS stops; the task resumes after the next launch."""

import asyncio
import signal
import time

from agents.task.conftest import finished, make_project, new_task, steps_of, store_for, wait_for
from agents.task.served import proxied
from agents.task.test_api import ids, read_events
from agents.task.test_durable import _at_least, _events_ok, _start
from zerolag.agents.task import durable, messages, service
from zerolag.app import drain_on_signals
from zerolag.assistant import runtime as jobs
from zerolag.config import Settings


async def _drain(app, timeout_s: float) -> bool:
    service.set_draining(app, True)  # as the API's stop does, then waits for the steps
    return await durable.drain(timeout_s)


async def _relaunch(app) -> None:
    await jobs.shutdown()
    service.set_draining(app, False)
    durable.resume_steps()
    await jobs.launch(app)
    await durable.recover(app)


async def test_drain_finishes_steps_then_resumes(running):
    project_id, _ = await make_project(running)
    store = store_for(running, project_id)
    task = await new_task(store, {"steps": 6, "delay": 0.4})
    await _start(running, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 2))  # a step is running
    assert await _drain(running, 5.0) is True  # it ran to its end
    assert service.draining(running)
    assert not durable._in_flight
    done_by_drain = len(await steps_of(store, task.id))
    await asyncio.sleep(0.8)
    assert len(await steps_of(store, task.id)) == done_by_drain  # no new step started
    assert (await store.get(task.id)).status == "running"
    await _relaunch(running)
    done = await finished(store, task.id)
    assert done.status == "succeeded"
    steps = await steps_of(store, task.id)
    assert sorted(steps) == list(range(6))  # every step once: the drained one was not cut short
    _events_ok(steps, 6)


async def test_drain_gives_up_when_a_step_outlasts_the_grace_period(running):
    project_id, _ = await make_project(running)
    store = store_for(running, project_id)
    task = await new_task(store, {"steps": 2, "delay": 3})
    await _start(running, store, task.id)
    await wait_for(lambda: _at_least(store, task.id, 1))
    started = time.monotonic()
    assert await _drain(running, 0.3) is False
    assert time.monotonic() - started < 2
    await _relaunch(running)
    assert (await finished(store, task.id)).status == "succeeded"


async def test_a_stream_open_while_the_api_stops_ends_in_time_and_resumes(running):
    async with proxied(running) as s:
        s.state.poll_s = 0.05
        task = await new_task(s.store, {"steps": 8, "delay": 0.3})
        await _start(running, s.store, task.id)
        reading = asyncio.create_task(read_events(s.client, task.id, timeout=15))
        await wait_for(lambda: _at_least(s.store, task.id, 2))
        started = time.monotonic()
        await _drain(running, 5.0)
        head, closed = await reading  # draining ends the stream
        assert closed and ids(head)
        await jobs.shutdown()
        assert time.monotonic() - started < 10
        service.set_draining(running, False)
        durable.resume_steps()
        await jobs.launch(running)
        await durable.recover(running)
        tail, _ = await read_events(s.client, task.id, count=1, last_id=ids(head)[-1])
        seen = ids(head) + ids(tail)
        assert seen == list(range(1, len(seen) + 1))
        assert (await finished(s.store, task.id)).status == "succeeded"


async def test_sigterm_drains_before_uvicorn_waits_for_streams(running):
    """The handler runs at SIGTERM, before uvicorn waits for open connections: draining flips
    at once, the open stream ends, new tasks get a 503, and the whole stop fits in the
    container's grace period."""
    async with proxied(running) as s:
        s.state.poll_s = 0.05
        task = await new_task(s.store, {"steps": 8, "delay": 0.3})
        await _start(running, s.store, task.id)
        reading = asyncio.create_task(read_events(s.client, task.id, timeout=15))
        await wait_for(lambda: _at_least(s.store, task.id, 2))
        chained = []
        before = signal.signal(signal.SIGTERM, lambda *a: chained.append(a))  # uvicorn's, here
        restore = drain_on_signals(running)
        try:
            handler = running.state.signal_drain
            assert signal.getsignal(signal.SIGTERM) is handler
            started = time.monotonic()
            handler(signal.SIGTERM, None)  # what the signal does; the old handler is the default
            assert service.draining(running) and len(chained) == 1  # then uvicorn's handler
            head, closed = await asyncio.wait_for(reading, 3)  # not after uvicorn's 20 s wait
            assert closed and ids(head)
            refused = await s.client.post("/v1/tasks", json={"input": "a"})
            assert (refused.status_code, refused.json()) == (503, {"detail": messages.DRAINING})
            await durable.drain(5.0)
            await jobs.shutdown()
            assert time.monotonic() - started < 10
        finally:
            restore()
            signal.signal(signal.SIGTERM, before)
        assert signal.getsignal(signal.SIGTERM) is not handler
        service.set_draining(running, False)
        durable.resume_steps()
        await jobs.launch(running)
        await durable.recover(running)
        tail, _ = await read_events(s.client, task.id, count=1, last_id=ids(head)[-1])
        seen = ids(head) + ids(tail)
        assert seen == list(range(1, len(seen) + 1))
        assert (await finished(s.store, task.id)).status == "succeeded"


def test_the_pool_and_drain_settings_have_the_planned_defaults():
    s = Settings(_env_file=None)
    assert (s.db_pool_size, s.db_max_overflow) == (20, 20)
    assert s.task_drain_s == 15.0
