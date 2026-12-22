"""Admission: queued tasks start in SQL order within the agent's `concurrency`, the owner's
`agent_tasks_per_owner_max` and `agent_tasks_max`; batch items within the task's window and
`agent_items_max` (Review Focus 2)."""

import asyncio
import contextlib
from collections import Counter

import pytest
from sqlalchemy import select

from agents.task.conftest import finished, make_project, new_task, store_for
from agents.task.durable_support import PROBE
from zerolag.agents.models import NativeTask
from zerolag.agents.task import admission, durable

NOOP = "agents.task.noop_task"
BATCH = "agents.task.batch_task"
LONG = {"steps": 100, "delay": 0.1}


@pytest.fixture(autouse=True)
def _test_workflows(monkeypatch):
    monkeypatch.setitem(durable.SHAPE_WORKFLOWS, "research", NOOP)
    monkeypatch.setitem(durable.SHAPE_WORKFLOWS, "batch", BATCH)


def _limits(app, **values) -> None:
    app.state.settings = app.state.settings.model_copy(update=values)


async def _started(app) -> list[str]:
    async with app.state.sessionmaker() as db:
        q = select(NativeTask.id).where(NativeTask.workflow_id.is_not(None))
        return list((await db.scalars(q)).all())


@contextlib.asynccontextmanager
async def _admitting(app, interval_s: float = 0.1):
    loop = asyncio.create_task(admission.run_admission(app, interval_s=interval_s))
    try:
        yield
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop


async def test_agent_concurrency_respected(running):
    app = running
    project, _ = await make_project(app)
    store = store_for(app, project)
    tasks = [await new_task(store, LONG, concurrency=2) for _ in range(5)]
    assert await admission.admit(app) == 2
    assert await admission.admit(app) == 0
    assert sorted(await _started(app)) == sorted(t.id for t in tasks[:2])  # oldest first
    # another agent of the same owner has its own concurrency
    other = store_for(app, (await make_project(app))[0])
    await new_task(other, LONG, concurrency=2)
    assert await admission.admit(app) == 1


async def test_owner_and_global_task_ceilings(running):
    app = running
    _limits(app, agent_tasks_per_owner_max=2, agent_tasks_max=3)
    a, owner_a = await make_project(app)
    a2, _ = await make_project(app, owner_a)
    a3, _ = await make_project(app, owner_a)
    b, owner_b = await make_project(app)
    b2, _ = await make_project(app, owner_b)
    c, _ = await make_project(app)
    ids = {}
    for name, project in (("a", a), ("a2", a2), ("a3", a3), ("b", b), ("b2", b2), ("c", c)):
        ids[name] = (await new_task(store_for(app, project), LONG)).id
    assert await admission.admit(app) == 3
    started = set(await _started(app))
    assert started == {ids["a"], ids["a2"], ids["b"]}  # a3 over its owner's 2; then the 3
    assert await admission.admit(app) == 0
    _limits(app, agent_tasks_max=20)
    assert await admission.admit(app) == 2  # b2 and c; a3 still over its owner's 2
    assert ids["a3"] not in await _started(app)


async def test_queued_task_starts_when_slot_frees(running):
    app = running
    project, _ = await make_project(app)
    store = store_for(app, project)
    first = await new_task(store, {"steps": 3, "delay": 0.2}, concurrency=1)
    second = await new_task(store, {"steps": 3, "delay": 0.2}, concurrency=1)
    assert await admission.admit(app) == 1
    assert (await store.get(second.id)).workflow_id is None  # waits, not refused
    async with _admitting(app):
        one = await finished(store, first.id)
        two = await finished(store, second.id)
    assert one.status == two.status == "succeeded"
    assert two.started_at >= one.finished_at


async def test_items_window_and_global_items_cap(running):
    app = running
    _limits(app, agent_items_max=5)
    stores = [store_for(app, (await make_project(app))[0]) for _ in range(3)]
    tasks = [
        await new_task(s, {"window": 4, "delay": 0.2}, items=list(range(6)), item_concurrency=4)
        for s in stores
    ]
    async with _admitting(app):
        for s, t in zip(stores, tasks, strict=True):
            assert (await finished(s, t.id)).status == "succeeded"
    for s, t in zip(stores, tasks, strict=True):
        assert await s.item_counts(t.id) == {"succeeded": 6}
    assert PROBE.peak_task_items <= 4
    assert 4 <= PROBE.peak_items <= 5


async def test_window_is_the_smaller_of_the_task_and_item_concurrency(running):
    app = running
    store = store_for(app, (await make_project(app))[0])
    task = await new_task(store, {"window": 8, "delay": 0.2}, items=list(range(6)))
    assert durable.item_window(task) == 4  # the default item_concurrency
    task = await new_task(store, {"window": 8, "delay": 0.2}, items=[1], item_concurrency=2)
    assert durable.item_window(task) == 2


async def test_thirty_tasks_eight_owners(running):
    """Review Focus 2: 30 batch tasks across 8 owners (one of them with two agents): no
    owner runs more than 5, at most 20 run in all, at most 40 items, and every queued task
    starts as slots free."""
    app = running
    owner_of: dict[str, str] = {}
    stores = []
    p0, owner0 = await make_project(app)
    p0b, _ = await make_project(app, owner0)
    plan = [(p0, owner0, 5, 3), (p0b, owner0, 5, 3)]  # project, owner, tasks, concurrency
    counts = [3, 3, 3, 3, 3, 3, 2]  # 20 more across 7 owners
    for n in counts:
        p, o = await make_project(app)
        plan.append((p, o, n, 10))
    assert sum(n for _, _, n, _ in plan) == 30 and len({o for _, o, _, _ in plan}) == 8
    tasks = []
    for project, owner, n, concurrency in plan:
        store = store_for(app, project)
        for _ in range(n):
            t = await new_task(
                store,
                {"window": 4, "delay": 1.0},
                items=list(range(4)),
                concurrency=concurrency,
                item_concurrency=4,
            )
            owner_of[t.id] = owner
            tasks.append((store, t))
        stores.append(store)

    peaks = {"owner": 0, "total": 0, "items": 0}
    done = asyncio.Event()

    async def sample() -> None:
        while not done.is_set():
            per_owner = Counter(owner_of[t] for t in PROBE.tasks)
            peaks["owner"] = max(peaks["owner"], max(per_owner.values(), default=0))
            peaks["total"] = max(peaks["total"], len(PROBE.tasks))
            peaks["items"] = max(peaks["items"], sum(PROBE.items.values()))
            await asyncio.sleep(0.01)

    # One pass fills the ceilings: 5 of owner 0's 10 (not 6), all 20 others would fit
    # their agents, but only 15 more fit Zerolag's 20.
    assert await admission.admit(app) == 20
    async with app.state.sessionmaker() as db:
        q = select(NativeTask.id).where(NativeTask.workflow_id.is_not(None))
        first = set((await db.scalars(q)).all())
    assert sum(owner_of[t] == owner0 for t in first) == 5
    sampler = asyncio.create_task(sample())
    try:
        async with _admitting(app):
            for store, t in tasks:
                assert (await finished(store, t.id, timeout=90)).status == "succeeded"
    finally:
        done.set()
        await sampler
    assert peaks["owner"] <= 5
    assert peaks["total"] <= 20
    assert peaks["items"] <= 40 and PROBE.peak_items <= 40
    assert PROBE.peak_items > 20  # the items' ceiling bound them, not only the windows


async def test_the_api_recovers_then_admits_after_launching_dbos(running):
    from zerolag.app import _start_task_agents

    app = running
    store = store_for(app, (await make_project(app))[0])
    task = await new_task(store, {"steps": 1, "delay": 0})
    loop = await _start_task_agents(app)  # recover admits it at once; the loop keeps on
    assert loop is not None
    try:
        assert (await finished(store, task.id)).status == "succeeded"
        later = await new_task(store, {"steps": 1, "delay": 0})
        assert (await finished(store, later.id)).status == "succeeded"
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop


async def test_no_admission_without_dbos(app):
    from zerolag.app import _start_task_agents

    assert await _start_task_agents(app) is None
    assert await admission.admit(app) == 0
