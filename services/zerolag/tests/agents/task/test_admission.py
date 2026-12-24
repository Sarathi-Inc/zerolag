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
from zerolag.agents.task import admission, durable, messages
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.assistant import runtime as jobs

NOOP = "agents.task.noop_task"
BATCH = "agents.task.probe_batch_task"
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


async def test_a_long_backlog_over_its_owners_limit_never_hides_another_owner(running):
    """Owner A runs at their limit with over a thousand tasks queued (older than everyone
    else's): owner B's new task still starts in the next pass."""
    app = running
    _limits(app, agent_tasks_per_owner_max=1)
    a, _ = await make_project(app)
    store_a = store_for(app, a)
    await new_task(store_a, LONG, concurrency=10)
    assert await admission.admit(app) == 1  # A is at their limit now
    async with app.state.sessionmaker() as db:
        db.add_all(
            NativeTask(
                project_id=a,
                env="deployed",
                session="",
                id=f"task_backlog{i:05d}",
                shape="research",
                input=LONG,
                limits={},
                plan_snapshot={"shape": "research", "concurrency": 10},
                runtime_version=RUNTIME_VERSION,
            )
            for i in range(1100)
        )
        await db.commit()
    b, _ = await make_project(app)
    store_b = store_for(app, b)
    task_b = await new_task(store_b, LONG)
    assert await admission.admit(app) == 1
    assert (await store_b.get(task_b.id)).workflow_id == task_b.id


async def test_a_task_whose_workflow_wont_start_ends_failed(running, monkeypatch):
    app = running
    store = store_for(app, (await make_project(app))[0])
    task = await new_task(store, LONG)

    async def broken(task_id, name):
        raise ValueError("no")

    real = durable._start_workflow
    monkeypatch.setattr(durable, "_start_workflow", broken)
    assert await admission.admit(app) == 0
    got = await store.get(task.id)
    assert got.status == "failed" and got.error == messages.UNEXPECTED
    other = await new_task(store, LONG)  # its slot was given back
    monkeypatch.setattr(durable, "_start_workflow", real)
    assert await admission.admit(app) == 1
    assert (await store.get(other.id)).workflow_id == other.id


async def test_a_start_cut_off_by_dbos_stopping_leaves_the_task_queued(running, monkeypatch):
    app = running
    store = store_for(app, (await make_project(app))[0])
    task = await new_task(store, LONG)

    async def stopping(task_id, name):
        await jobs.shutdown()
        raise RuntimeError("DBOS is stopping")

    monkeypatch.setattr(durable, "_start_workflow", stopping)
    assert await admission.admit(app) == 0
    got = await store.get(task.id)
    assert got.status == "queued" and got.workflow_id is None and got.error is None


@pytest.mark.parametrize("now", ["batch", "research"])
async def test_a_queued_task_of_an_agent_redeployed_as_the_other_shape_is_interrupted(running, now):
    """The template's startup rule (`start_orphans`): a queued task whose agent now runs the
    other shape ends `interrupted` with INTERRUPTED_UPDATE; of the same shape, it starts (on
    the build it was made with)."""
    from agents.fakes import TOOLS
    from agents.task.native_agent import agent_config
    from zerolag.generate.models import Build
    from zerolag.runtime.models import AgentRuntime

    app = running
    project, owner = await make_project(app)
    async with app.state.sessionmaker.begin() as db:
        build = Build(project_id=project, owner_id=owner, prd_version=1, status="ready")
        db.add(build)
        await db.flush()
        db.add(
            AgentRuntime(
                project_id=project,
                owner_id=owner,
                slug=f"s-{project[:8]}",
                deployed_build_id=build.id,
                deployed_status="running",
            )
        )
        build_id = build.id
    # the redeployed build's config (as `config.for_build` would read it)
    app.state.__dict__.setdefault("agent_configs", {})[build_id] = agent_config(
        TOOLS, task={"shape": now}
    )
    store = store_for(app, project)
    task = await new_task(store, LONG)  # research, made on an earlier build
    started = await admission.admit(app)
    after = await store.get(task.id)
    if now == "batch":
        assert started == 0 and not after.workflow_id
        assert after.status == "interrupted" and after.error == messages.INTERRUPTED_UPDATE
        assert await store.event_seq(task.id, "status:end")
    else:
        assert started == 1 and after.workflow_id == task.id


async def test_check_tasks_skip_the_owner_and_global_ceilings_but_keep_concurrency(running):
    """A build check's tasks are the owner's metered work, like check runs (exempt from the
    run ceilings): they never wait for, or take, an owner's or Zerolag's task slots, but
    their agent's own `concurrency` still holds."""
    app = running
    _limits(app, agent_tasks_per_owner_max=1, agent_tasks_max=1)
    project, owner = await make_project(app)
    deployed = await new_task(store_for(app, project), LONG)
    assert await admission.admit(app) == 1  # the owner's and Zerolag's one slot, taken
    check = store_for(app, project, "check", "chk1")
    first = await new_task(check, LONG, concurrency=1)
    second = await new_task(check, LONG, concurrency=1)
    other, _ = await make_project(app, owner)
    waiting = await new_task(store_for(app, other), LONG)
    assert await admission.admit(app) == 1  # the check's one, past both ceilings
    started = set(await _started(app))
    assert started == {deployed.id, first.id}
    assert second.id not in started  # its agent's concurrency of 1
    assert waiting.id not in started  # the check took no deployed slot, nor freed one
    assert await admission.admit(app) == 0


async def test_a_request_cancelled_mid_admit_leaves_no_stuck_slot(running, monkeypatch):
    """A request that creates a task and is cancelled between storing the workflow id and
    starting the workflow (a proxy timeout, a client gone) leaves no task counted as running
    without a workflow: the start goes on without it, and the task runs."""
    from agents.task.native_agent import agent_config
    from zerolag.agents.task import service

    app = running
    store = store_for(app, (await make_project(app))[0])
    state = service.TaskAgent(host=app, config=agent_config([]), scope=store.scope, store=store)

    async def any_body(state, body):
        return None

    monkeypatch.setattr(service, "check_body", any_body)
    reached, gate = asyncio.Event(), asyncio.Event()
    real = durable._start_workflow

    async def slow(task_id, name):
        reached.set()
        await gate.wait()
        await real(task_id, name)

    monkeypatch.setattr(durable, "_start_workflow", slow)
    request = asyncio.create_task(service.create_task(state, {"input": {"steps": 1}}))
    await asyncio.wait_for(reached.wait(), 10)
    request.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await request
    gate.set()
    async with app.state.sessionmaker() as db:
        [task_id] = (await db.scalars(select(NativeTask.id))).all()
    assert (await finished(store, task_id)).status == "succeeded"


async def test_the_tick_requeues_a_task_whose_workflow_never_started(running, monkeypatch):
    """A row with a workflow id but no DBOS workflow (its start was lost) counts as running;
    past a short grace the admission tick gives it back to the queue, and it starts."""
    app = running
    monkeypatch.setattr(admission, "ORPHAN_GRACE_S", 0.2)
    store = store_for(app, (await make_project(app))[0])
    task = await new_task(store, {"steps": 1, "delay": 0}, concurrency=1)
    await store.set_workflow(task.id, task.id, jobs.APP_VERSION)  # stored, never started
    other = await new_task(store, {"steps": 1, "delay": 0}, concurrency=1)
    assert await admission.admit(app) == 0  # the lost start holds the agent's one slot
    async with _admitting(app):
        assert (await finished(store, task.id)).status == "succeeded"
        assert (await finished(store, other.id)).status == "succeeded"


async def test_a_deployed_agent_that_doesnt_serve_starts_no_queued_task(running):
    """An undeployed (or failed) deployed agent has no model token: its queued tasks wait
    instead of starting only to fail; other agents' tasks start as usual."""
    from zerolag.runtime.models import AgentRuntime

    app = running
    project, owner = await make_project(app)
    async with app.state.sessionmaker.begin() as db:
        db.add(
            AgentRuntime(
                project_id=project,
                owner_id=owner,
                slug=f"s-{project[:8]}",
                deployed_status="stopped",
            )
        )
    offline = await new_task(store_for(app, project), LONG)
    other = await new_task(store_for(app, (await make_project(app))[0]), LONG)
    assert await admission.admit(app) == 1
    assert set(await _started(app)) == {other.id}
    async with app.state.sessionmaker.begin() as db:
        rt = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project))
        rt.deployed_status = "running"
    assert await admission.admit(app) == 1
    assert offline.id in await _started(app)


async def test_one_owners_batches_never_take_every_item_slot(running):
    """Owner A's wide batches hold at most `agent_items_per_owner_max` item slots, so owner
    B's batch still makes progress inside the global `agent_items_max`."""
    app = running
    _limits(app, agent_items_max=6, agent_items_per_owner_max=4)
    a, owner_a = await make_project(app)
    a2, _ = await make_project(app, owner_a)
    slow = {"window": 4, "delay": 0.6}
    a_tasks = [
        (store_for(app, p), await new_task(store_for(app, p), slow, items=list(range(8)),
                                           item_concurrency=4))
        for p in (a, a2)
    ]  # fmt: skip
    peak_a = 0

    def running_a() -> int:
        return sum(PROBE.items[t.id] for _s, t in a_tasks)

    async with _admitting(app):
        for _ in range(200):  # A's items fill what they may
            if running_a() >= 4:
                break
            await asyncio.sleep(0.02)
        b_store = store_for(app, (await make_project(app))[0])
        b_task = await new_task(b_store, {"window": 2, "delay": 0.05}, items=[0, 1],
                                item_concurrency=2)  # fmt: skip

        async def b_done():
            peak = running_a()
            got = await b_store.get(b_task.id)
            return (got.status == "succeeded", peak)

        while True:
            done, peak = await b_done()
            peak_a = max(peak_a, peak)
            if done:
                break
            await asyncio.sleep(0.02)
        a_still_running = [(await s.get(t.id)).status for s, t in a_tasks]
        assert "running" in a_still_running  # B finished while A's batches went on
        for s, t in a_tasks:
            assert (await finished(s, t.id, timeout=30)).status == "succeeded"
    assert peak_a <= 4
    assert PROBE.peak_items <= 6


def test_the_per_owner_items_ceiling_default():
    from zerolag.config import Settings

    assert Settings(_env_file=None).agent_items_per_owner_max == 16
