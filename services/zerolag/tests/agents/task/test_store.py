"""The task store on Zerolag's Postgres: a port of `templates/task/tests/test_taskstore.py`
(the SQLite-only and old-database-column tests are dropped), plus scope and concurrency."""

import asyncio
import time
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from zerolag.accounts.models import User
from zerolag.agents.models import NativeTask, NativeTaskEvent, NativeTaskNote
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import messages
from zerolag.agents.task import store as ts
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.builder.models import Project

LIMITS = {"time_s": 1800, "tool_calls": 150, "cost_usd": 2.0}
SNAPSHOT = {"prompt": "p", "shape": "research", "tools": ["web_search"], "limits": LIMITS}


async def _project(app) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email=f"o-{uuid.uuid4().hex[:8]}@x.io", password_hash="x")
        db.add(user)
        await db.flush()
        project = Project(owner_id=user.id, title="t", prompt="p")
        db.add(project)
        await db.commit()
        return project.id


@pytest_asyncio.fixture
async def store(app):
    scope = AgentScope(await _project(app), "deployed")
    return ts.TaskStore(app.state.sessionmaker, scope, "build_1")


async def make(store, **kw):
    args = {
        "input": "find x",
        "items": None,
        "instruction": None,
        "limits": LIMITS,
        "webhook_url": None,
        "idempotency_key": None,
        "plan_snapshot": SNAPSHOT,
    }
    task, _ = await store.create(**{**args, **kw})
    return task


async def test_create_and_get(store):
    task, created = await store.create(
        input="find x",
        items=None,
        instruction="be brief",
        limits=LIMITS,
        webhook_url="https://example.com/h",
        idempotency_key=None,
        plan_snapshot=SNAPSHOT,
    )
    assert created
    assert task.id.startswith("task_") and len(task.id) == 37
    got = await store.get(task.id)
    assert got.status == "queued" and got.shape == "research"
    assert got.input == "find x" and got.instruction == "be brief"
    assert got.limits == LIMITS and got.plan_snapshot == SNAPSHOT
    assert got.running_s == 0 and got.created_at.tzinfo is not None
    assert got.started_at is None and got.finished_at is None
    assert got.build_id == "build_1" and got.runtime_version == RUNTIME_VERSION
    assert await store.get("task_nope") is None
    assert await store.count("queued") >= 1
    # a None JSON value is SQL NULL (as in the template), so `IS NULL` queries find it
    async with store.sessions() as s:
        q = select(NativeTask.id).where(NativeTask.seq == got.seq, NativeTask.result.is_(None))
        assert (await s.execute(q)).scalar_one() == task.id
    batch = await make(store, input=None, items=["a"])
    async with store.sessions() as s:
        q = select(NativeTask.id).where(NativeTask.id == batch.id, NativeTask.input.is_(None))
        assert (await s.execute(q)).scalar_one() == batch.id


async def test_idempotent_create_returns_existing(store):
    key = uuid.uuid4().hex
    a, first = await store.create("x", None, None, LIMITS, None, key, SNAPSHOT)
    b, second = await store.create("x", None, None, LIMITS, None, key, SNAPSHOT)
    assert first and not second and a.id == b.id
    assert await store.has_key(key) and not await store.has_key(key + "nope")
    items = [{"q": 1}, {"q": 2}]
    c, _ = await store.create(None, items, None, LIMITS, None, key + "b", SNAPSHOT)
    d, again = await store.create(None, items, None, LIMITS, None, key + "b", SNAPSHOT)
    assert c.shape == "batch" and not again and c.id == d.id


async def test_idempotent_create_racing_makes_one_task(store):
    key = uuid.uuid4().hex
    got = await asyncio.gather(
        *(store.create("x", None, None, LIMITS, None, key, SNAPSHOT) for _ in range(5))
    )
    assert len({t.id for t, _ in got}) == 1
    assert sum(created for _, created in got) == 1


async def test_idempotency_conflict_raises(store):
    key = uuid.uuid4().hex
    await store.create("x", None, None, LIMITS, None, key, SNAPSHOT)
    with pytest.raises(ts.IdempotencyConflict) as e:
        await store.create("different", None, None, LIMITS, None, key, SNAPSHOT)
    assert str(e.value) == messages.IDEMPOTENCY_CONFLICT


async def test_event_seq_is_gapless_under_concurrency(store):
    task = await make(store)
    seqs = await asyncio.gather(
        *(store.append_event(task.id, "status", {"n": i}) for i in range(50))
    )
    assert sorted(seqs) == list(range(1, 51))
    other = await make(store)
    assert await store.append_event(other.id, "plan", {}) == 1


async def test_terminal_status_is_final(store):
    task = await make(store)
    assert await store.set_status(task.id, "running") is True
    running = await store.get(task.id)
    assert running.started_at is not None and running.finished_at is None
    assert await store.set_status(task.id, "succeeded", result={"report": "ok"}) is True
    done = await store.get(task.id)
    assert done.status == "succeeded" and done.result == {"report": "ok"}
    assert done.finished_at is not None
    assert await store.set_status(task.id, "failed", error="boom") is False
    assert await store.set_status(task.id, "running") is False
    again = await store.get(task.id)
    assert again.status == "succeeded" and again.error is None
    assert again.finished_at == done.finished_at


async def test_add_usage_accumulates(store):
    task = await make(store)
    await store.add_usage(
        task.id, tokens_in=10, tokens_out=5, cost_usd=0.5, tool_calls=1, running_s=2.5
    )
    u = await store.add_usage(
        task.id, tokens_in=1, tokens_out=2, cost_usd=0.25, tool_calls=2, running_s=1.0
    )
    assert (u.tokens_in, u.tokens_out, u.cost_usd, u.tool_calls, u.running_s) == (
        11,
        7,
        0.75,
        3,
        3.5,
    )
    assert (await store.get(task.id)).tool_calls == 3


async def test_events_after(store):
    task = await make(store)
    for i in range(5):
        await store.append_event(task.id, "tool_call", {"i": i})
    rows = await store.events_after(task.id, 2)
    assert [e.seq for e in rows] == [3, 4, 5] and rows[0].data == {"i": 2}
    assert rows[0].type == "tool_call" and rows[0].at.tzinfo is not None
    assert [e.seq for e in await store.events_after(task.id, 0, limit=2)] == [1, 2]
    assert await store.events_after(task.id, 5) == []


async def test_items_page(store):
    task = await make(store, input=None, items=[f"i{n}" for n in range(5)])
    assert task.shape == "batch"
    await store.put_items(task.id, ["i0", "i1", "i2", "i3", "i4", "i5"])
    first, cursor = await store.items_page(task.id, None, 4)
    assert [i.index for i in first] == [0, 1, 2, 3] and cursor == 3
    rest, cursor = await store.items_page(task.id, cursor, 4)
    assert [i.index for i in rest] == [4, 5] and cursor is None
    await store.set_item(task.id, 2, status="succeeded", result={"a": 1}, usage={"cost_usd": 0.1})
    item = await store.item(task.id, 2)
    assert item.status == "succeeded" and item.result == {"a": 1} and item.input == "i2"
    assert (await store.item(task.id, 1)).status == "queued"
    assert await store.item(task.id, 99) is None


async def test_page_tasks(store):
    ids = [(await make(store, input=f"t{i}")).id for i in range(3)]
    await store.set_status(ids[1], "cancelled")
    rows, cursor = await store.page(None, 2, None)
    assert [t.id for t in rows] == [ids[2], ids[1]] and cursor is not None
    rest, cursor = await store.page(None, 2, cursor)
    assert ids[0] in [t.id for t in rest]
    cancelled, _ = await store.page("cancelled", 10, None)
    assert [t.id for t in cancelled] == [ids[1]]
    both, _ = await store.page(["cancelled", "queued"], 10, None)
    assert [t.id for t in both] == list(reversed(ids))


async def test_notes_capped(store):
    task = await make(store)
    first = await store.add_note(task.id, "x" * 3000, ["https://a.example"])
    note = (await store.notes(task.id))[0]
    assert note.id == first and len(note.text) == 2000 and note.sources == ["https://a.example"]
    for _ in range(199):
        await store.add_note(task.id, "n", [])
    with pytest.raises(ts.NoteLimit) as e:
        await store.add_note(task.id, "one too many", [])
    assert str(e.value) == messages.NOTE_LIMIT == "This task already has 200 notes."
    assert len(await store.notes(task.id)) == 200


async def test_plan_and_turns(store):
    task = await make(store)
    await store.set_plan(task.id, [{"text": "a", "status": "todo"}])
    await store.set_plan(
        task.id, [{"text": "b", "status": "done"}, {"text": "c", "status": "todo"}]
    )
    assert await store.plan(task.id) == [
        {"text": "b", "status": "done"},
        {"text": "c", "status": "todo"},
    ]
    assert await store.notes(task.id) == []
    t1 = await store.save_turn(task.id, "turn-1", [{"role": "user", "content": "hi"}])
    assert await store.save_turn(task.id, "turn-1", [{"role": "user", "content": "hi"}]) == t1
    await store.save_turn(task.id, "turn-2", [{"role": "assistant", "content": "yo"}])
    await store.save_turn(task.id, "turn-3", [])
    got = await store.turns(task.id, 2)
    assert [t.step_key for t in got] == ["turn-2", "turn-3"]
    assert (await store.turn(t1)).step_key == "turn-1"
    assert (await store.find_turn(task.id, "turn-2")).messages[0]["content"] == "yo"
    await store.update_turn(task.id, "turn-3", [{"role": "tool"}])
    assert (await store.find_turn(task.id, "turn-3")).messages == [{"role": "tool"}]
    assert await store.find_turn(task.id, "turn-9") is None


async def test_event_for_missing_task_fails_fast(store):
    started = time.monotonic()
    with pytest.raises(LookupError):
        await store.append_event("task_missing", "status", {})
    assert time.monotonic() - started < 1


async def test_event_key_makes_append_idempotent(store):
    task = await make(store)
    a = await store.append_event(task.id, "tool_call", {"n": 1}, key="step-1")
    await store.append_event(task.id, "tool_call", {"n": 2})
    again = await store.append_event(task.id, "tool_call", {"n": 1}, key="step-1")
    assert again == a == 1
    assert await store.event_seq(task.id, "step-1") == 1
    assert await store.event_seq(task.id, "nope") is None
    assert len(await store.events_after(task.id, 0)) == 2
    assert await store.append_event(task.id, "status", {}, key="step-2") == 3
    seqs = await asyncio.gather(
        *(store.append_event(task.id, "cost", {}, key="same") for _ in range(10))
    )
    assert len(set(seqs)) == 1 and len(await store.events_after(task.id, 0)) == 4


async def test_status_end_is_always_the_last_event(store):
    task = await make(store)
    await store.append_event(task.id, "note", {"n": 1})
    end = await store.append_event(task.id, "status", {"status": "cancelled"}, key="status:end")
    assert end == 2
    # nothing after the end: keyed or not, the event is refused and the counter doesn't move
    assert await store.append_event(task.id, "tool_call", {"n": 2}, key="late") is None
    assert await store.append_event(task.id, "cost", {}) is None
    # a repeat of the end itself still returns its seq
    assert await store.append_event(task.id, "status", {}, key="status:end") == end
    got = await store.events_after(task.id, 0)
    assert [(e.seq, e.type) for e in got] == [(1, "note"), (2, "status")]
    assert (await store.get(task.id)).event_seq == 2
    # other tasks are not affected
    other = await make(store)
    assert await store.append_event(other.id, "note", {}) == 1


async def test_finished_items_are_final(store):
    task = await make(store, input=None, items=["a", "b", "c"])
    assert await store.set_item(task.id, 0, status="succeeded", result="ok")
    assert not await store.set_item(task.id, 0, status="skipped")
    assert (await store.item(task.id, 0)).status == "succeeded"
    await store.set_item(task.id, 1, status="running")
    assert await store.has_unfinished_items(task.id)
    assert await store.skip_unfinished_items(task.id) == 2
    assert not await store.has_unfinished_items(task.id)
    assert await store.item_counts(task.id) == {"succeeded": 1, "skipped": 2}
    usage = await store.add_item_usage(task.id, 1, running_s=1.5, cost_usd=0.1)
    usage = await store.add_item_usage(task.id, 1, running_s=1.0)
    assert usage == {"running_s": 2.5, "cost_usd": 0.1}


async def test_failed_items_and_results(store):
    task = await make(store, input=None, items=["a", "b", "c"])
    await store.set_item(task.id, 0, status="succeeded", result={"x": 1})
    await store.set_item(task.id, 2, status="failed", error="It broke.")
    assert await store.failed_items(task.id) == [{"index": 2, "error": "It broke."}]
    rows = await store.item_results(task.id, 10_000)
    assert rows[0] == {"index": 0, "status": "succeeded", "result": {"x": 1}}
    assert rows[2] == {"index": 2, "status": "failed", "error": "It broke."}
    assert len(await store.item_results(task.id, 60)) == 1
    assert await store.batch_result(task.id) == {
        "items": 3,
        "succeeded": 1,
        "failed": [{"index": 2, "error": "It broke."}],
        "skipped": 0,
    }


async def test_ended_batches_and_deliveries(store):
    batch = await make(store, input=None, items=["a", "b"])
    research = await make(store, webhook_url="https://example.com/h")
    await store.set_status(batch.id, "cancelled")
    await store.set_status(research.id, "succeeded")
    assert [t.id for t in await store.ended_batches_with_unfinished_items()] == [batch.id]
    await store.end_batch_items(batch.id)
    assert await store.ended_batches_with_unfinished_items() == []
    assert (await store.get(batch.id)).result["skipped"] == 2
    since = (await store.get(research.id)).created_at
    assert [t.id for t in await store.ended_without_delivery(since)] == [research.id]
    await store.add_delivery(research.id, "task.succeeded", "wh_1", 1, 500, None)
    await store.add_delivery(research.id, "task.succeeded", "wh_1", 1, 500, None)
    assert len(await store.deliveries(research.id)) == 1
    assert await store.ended_without_delivery(since) == []
    queued = await make(store)
    assert [t.id for t in await store.unfinished()] == [queued.id]
    await store.set_workflow(queued.id, "wf_1", "v1")
    await store.set_webhook_url(queued.id, "https://example.com/x")
    got = await store.get(queued.id)
    assert (got.workflow_id, got.app_version, got.webhook_url) == (
        "wf_1",
        "v1",
        "https://example.com/x",
    )


async def test_overlapping_windows_count_once(store):
    task = await make(store)
    base = 1_000_000.0
    for start, end in ((base, base + 10), (base + 5, base + 12), (base + 20, base + 21)):
        usage = await store.add_usage(
            task.id,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0,
            tool_calls=0,
            running_s=99,
            window=(start, end),
        )
    assert usage.running_s == pytest.approx(13)


async def test_exchanges_load_full_content_only_for_the_newest(store):
    task = await make(store)
    for i in range(9):
        use = {"id": f"t{i}", "name": "web_search", "input": {"query": f"q{i}"}}
        record = {"kind": "tool", "tool_use": use, "ok": i != 1, "content": f"result {i}"}
        await store.save_turn(task.id, f"turn{i}:tool0", record)
        await store.save_turn(task.id, f"turn{i}", {"kind": "model", "content": []})
    await store.save_turn(task.id, "item1:turn0:tool0", {"kind": "tool", "tool_use": use})
    got = await store.exchanges(task.id, "turn", 6)
    assert len(got) == 9
    assert got[0] == {"tool_use": {"name": "web_search", "input": {"query": "q0"}}, "ok": True}
    assert got[1]["ok"] is False and "content" not in got[2]
    assert [g["content"] for g in got[3:]] == [f"result {i}" for i in range(3, 9)]
    assert len(await store.exchanges(task.id, "item1:", 6)) == 1
    assert await store.exchanges(task.id, "item2:", 6) == []
    skill = {"kind": "tool", "tool_use": {"id": "s", "name": "use_skill", "input": {}}}
    await store.save_turn(task.id, "turn9:tool0", skill)
    assert await store.skill_calls(task.id, "turn") == 1
    assert await store.skill_calls(task.id, "item1:") == 0


async def test_tasks_kept_apart_by_scope(app):
    pid, other_pid = await _project(app), await _project(app)
    sm = app.state.sessionmaker
    deployed = ts.TaskStore(sm, AgentScope(pid, "deployed"), "b1")
    check_a = ts.TaskStore(sm, AgentScope(pid, "check", "a"), "b2")
    check_b = ts.TaskStore(sm, AgentScope(pid, "check", "b"), None)
    elsewhere = ts.TaskStore(sm, AgentScope(other_pid, "deployed"), "b3")
    stores = (deployed, check_a, check_b, elsewhere)
    # the same Idempotency-Key in each scope makes a task in each
    made = [(await s.create("x", None, None, LIMITS, None, "k", SNAPSHOT)) for s in stores]
    assert all(created for _, created in made)
    tasks = [t for t, _ in made]
    assert (await check_b.get(tasks[2].id)).build_id is None
    for i, s in enumerate(stores):
        assert await s.count() == 1
        assert [t.id for t in (await s.page(None, 10, None))[0]] == [tasks[i].id]
        assert [t.id for t in await s.unfinished()] == [tasks[i].id]
        for j, t in enumerate(tasks):
            if i != j:
                assert await s.get(t.id) is None
    # another scope's task can't be written through this store
    with pytest.raises(LookupError):
        await check_a.append_event(tasks[0].id, "status", {})
    assert await check_a.set_status(tasks[0].id, "failed") is False
    await check_a.add_note(tasks[1].id, "mine", [])
    assert await deployed.notes(tasks[1].id) == []
    assert await deployed.event_seq(tasks[1].id, "k") is None
    await check_a.append_event(tasks[1].id, "status", {}, key="k")
    assert await deployed.event_seq(tasks[1].id, "k") is None
    assert await deployed.events_after(tasks[1].id, 0) == []
    # removing a check scope removes its tasks and what hangs off them, nothing else
    await ts.delete_task_scope(sm, check_a.scope)
    assert await check_a.count() == 0
    async with sm() as s:
        q = select(NativeTaskEvent.id).where(NativeTaskEvent.task_pk == tasks[1].seq)
        assert (await s.execute(q)).all() == []
        q = select(NativeTaskNote.id).where(NativeTaskNote.task_pk == tasks[1].seq)
        assert (await s.execute(q)).all() == []
    for s in (deployed, check_b, elsewhere):
        assert await s.count() == 1
    with pytest.raises(ValueError):
        await ts.delete_task_scope(sm, deployed.scope)
    assert await deployed.count() == 1


async def test_gapless_seq_under_concurrency_postgres(app, store):
    """Writers on separate engines (their own connections) still get 1, 2, 3, ... and a
    racing `status:end` is always the last event stored."""
    url = app.state.engine.url
    engines = [create_async_engine(url) for _ in range(3)]
    try:
        stores = [
            ts.TaskStore(async_sessionmaker(e, expire_on_commit=False), store.scope, None)
            for e in engines
        ]
        task = await make(store)
        writes = [stores[i % 3].append_event(task.id, "note", {"i": i}) for i in range(30)]
        keyed = [stores[i % 3].append_event(task.id, "cost", {}, key="same") for i in range(9)]
        seqs = await asyncio.gather(*writes, *keyed)
        assert sorted(set(seqs)) == list(range(1, 32))
        assert len(set(seqs[30:])) == 1

        racing = [stores[i % 3].append_event(task.id, "note", {}) for i in range(20)]
        end = stores[0].append_event(task.id, "status", {"status": "stopped"}, key=ts.END_KEY)
        got = await asyncio.gather(*racing, end)
        events = await store.events_after(task.id, 0, limit=1000)
        assert [e.seq for e in events] == list(range(1, len(events) + 1))
        assert events[-1].key == ts.END_KEY and events[-1].seq == got[-1]
        stored = [s for s in got[:-1] if s is not None]
        assert sorted(stored) == list(range(32, got[-1]))
        assert (await store.get(task.id)).event_seq == len(events)
    finally:
        for e in engines:
            await e.dispose()
