"""Moving a task container's history inside Zerolag (`agents/legacy.py`, kind `tasks`): every
table of the template's `tasks.db` (tasks, events, items, turns, notes, deliveries) is copied
into the deployed scope, ids, numbers and times kept. Finished tasks are copied as they are;
tasks still queued or running end `interrupted` with the update sentence, and their ending
(final event, skipped items, webhook) is written inside Zerolag once (`end_interrupted`). A
copy can be repeated; one never changes a task whose ending Zerolag has written."""

# ruff: noqa: F401

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from agents.task.legacy_tasks import (
    HOOK,
    NAME,
    TASKS_DB,
    VOLUME,
    legacy_task_agent,
    native_store,
    put_db,
    template_tasks,
)
from zerolag.agents import legacy
from zerolag.agents.models import NativeTask, NativeTaskNote, NativeTaskTurn
from zerolag.agents.task import messages
from zerolag.runtime.target import FakeTarget

MOVE_FAILED = "This agent's history couldn't be moved yet. Try again later."


@pytest.fixture(autouse=True)
async def _settled(app):
    from test_runtime_deploy import settle_all

    yield
    await settle_all(app)


async def _copy(app, a, **kw):
    return await legacy.copy_from_container(app, a["pid"], NAME, a["build_id"], kind="tasks", **kw)


async def test_tasks_copied_with_their_history(app, fake_target: FakeTarget):
    async with template_tasks() as t:
        done = await t.task("succeeded", webhook_url=HOOK, result={"report": "Shop A wins"})
        batch = await t.task("succeeded", items=[{"q": 1}, {"q": 2}])
        busy = await t.task("running", webhook_url=HOOK)
        waiting = await t.task("queued")
        src = {r.id: r for r in [await t.store.get(i) for i in (done, batch, busy, waiting)]}
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    report = await _copy(app, a)
    assert (report.tasks, report.interrupted) == (4, 2)

    store = native_store(app, a["pid"])
    got = await store.get(done)
    assert got.status == "succeeded" and got.result == {"report": "Shop A wins"}
    assert got.created_at == src[done].created_at.replace(tzinfo=UTC)
    assert got.finished_at == src[done].finished_at.replace(tzinfo=UTC)
    assert (got.tokens_in, got.tokens_out, got.tool_calls) == (120, 40, 3)
    assert got.running_s == pytest.approx(4.5) and got.cost_usd == pytest.approx(0.01)
    assert got.plan_snapshot["tools"] == ["web_search"] and got.limits == {"max_minutes": 30}
    assert got.webhook_url == HOOK and got.build_id == a["build_id"]
    assert got.runtime_version == "container" and got.event_seq == 3
    events = await store.events_after(done, 0)
    assert [(e.seq, e.type, e.key) for e in events] == [
        (1, "note", "note:0"), (2, "note", "note:1"), (3, "status", "status:end"),
    ]  # fmt: skip
    assert [(d.event, d.attempt, d.status_code) for d in await store.deliveries(done)] == [
        ("succeeded", 1, 200)
    ]
    assert [n.text for n in await store.notes(done)] == ["Shop A refunds in 30 days."]
    assert await store.plan(done) == [{"text": "Read the policies", "status": "done"}]
    turn = await store.find_turn(done, "turn:1")
    assert turn.messages == [{"role": "user", "content": "go"}]

    items, _ = await store.items_page(batch, None, 10)
    assert [(i.index, i.status, i.input) for i in items] == [
        (0, "succeeded", {"q": 1}), (1, "queued", {"q": 2}),
    ]  # fmt: skip

    for tid in (busy, waiting):
        moved = await store.get(tid)
        assert moved.status == "interrupted" and moved.error == messages.INTERRUPTED_UPDATE
        assert moved.finished_at is not None
        # its ending is written inside Zerolag (end_interrupted), not by the copy
        assert await store.event_seq(tid, "status:end") is None
    await a["c"].aclose()


async def test_a_task_copy_can_be_repeated(app, fake_target):
    async with template_tasks() as t:
        await t.task("succeeded", webhook_url=HOOK)
        await t.task("running", items=["x", "y"])
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    first = await _copy(app, a)
    again = await _copy(app, a)
    after = await _copy(app, a, update=False)
    assert first.tasks == 2 and again.tasks == 0 and after.tasks == 0
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(NativeTask)) == 2
        assert await s.scalar(select(func.count()).select_from(NativeTaskNote)) == 4
        assert await s.scalar(select(func.count()).select_from(NativeTaskTurn)) == 2
    await a["c"].aclose()


async def test_a_task_the_container_finished_meanwhile_is_updated(app, fake_target):
    async with template_tasks() as t:
        busy = await t.task("running", webhook_url=HOOK)
        a = await legacy_task_agent(app, fake_target, t.bytes())
        await _copy(app, a)
        assert (await native_store(app, a["pid"]).get(busy)).status == "interrupted"
        await t.finish(busy, "succeeded", result={"report": "late"})
        put_db(fake_target, t.bytes())
    report = await _copy(app, a)
    assert report.tasks == 1 and report.interrupted == 0
    store = native_store(app, a["pid"])
    got = await store.get(busy)
    assert got.status == "succeeded" and got.result == {"report": "late"}
    assert got.error is None
    assert await store.event_seq(busy, "status:end") == 3
    assert len(await store.deliveries(busy)) == 1
    await a["c"].aclose()


async def test_end_interrupted_writes_each_ending_once(app, fake_target):
    async with template_tasks() as t:
        busy = await t.task("running", items=["x", "y"])
        done = await t.task("succeeded")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    await _copy(app, a)
    assert await legacy.end_interrupted(app, a["pid"]) == 1
    assert await legacy.end_interrupted(app, a["pid"]) == 0
    store = native_store(app, a["pid"])
    events = await store.events_after(busy, 0)
    assert [e.seq for e in events] == [1, 2, 3]  # its own two, then the ending: gapless
    assert events[-1].key == "status:end"
    assert events[-1].data == {"status": "interrupted", "error": messages.INTERRUPTED_UPDATE}
    items, _ = await store.items_page(busy, None, 10)
    assert [i.status for i in items] == ["succeeded", "skipped"]
    assert [e.seq for e in await store.events_after(done, 0)] == [1, 2, 3]
    await a["c"].aclose()


async def test_a_copy_never_changes_a_task_whose_ending_zerolag_wrote(app, fake_target):
    async with template_tasks() as t:
        busy = await t.task("running")
        a = await legacy_task_agent(app, fake_target, t.bytes())
        await _copy(app, a)
        await legacy.end_interrupted(app, a["pid"])
        await t.finish(busy, "succeeded")  # too late: it was already moved
        put_db(fake_target, t.bytes())
    await _copy(app, a)
    store = native_store(app, a["pid"])
    got = await store.get(busy)
    assert got.status == "interrupted" and got.event_seq == 3
    events = await store.events_after(busy, 0)
    assert [(e.seq, e.data.get("status")) for e in events][-1] == (3, "interrupted")
    await a["c"].aclose()


async def test_unfinished_tasks_counts_the_containers(app, fake_target):
    async with template_tasks() as t:
        await t.task("running")
        await t.task("queued")
        await t.task("failed")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    assert await legacy.unfinished_tasks(app, NAME) == 2
    fake_target.files[NAME] = {}
    with pytest.raises(legacy.LegacyUnreadable):
        await legacy.unfinished_tasks(app, NAME)
    await a["c"].aclose()


async def test_a_malformed_tasks_file_gives_the_move_sentence(app, fake_target):
    a = await legacy_task_agent(app, fake_target, b"not a database")
    with pytest.raises(legacy.LegacyUnreadable) as e:
        await _copy(app, a)
    assert str(e.value) == MOVE_FAILED
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(NativeTask)) == 0
    await a["c"].aclose()


async def test_a_task_agents_volume_is_copied_when_its_container_is_gone(app, fake_target):
    async with template_tasks() as t:
        done = await t.task("succeeded")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    fake_target.images[f"zerolag-agent/refund-helper:{a['build_id']}"] = {}
    del fake_target.containers[NAME]
    report = await legacy.copy_from_volume(
        app, a["pid"], "refund-helper", a["build_id"], kind="tasks"
    )
    assert report.tasks == 1
    assert (await native_store(app, a["pid"]).get(done)).status == "succeeded"
    fake_target.volume_files[VOLUME] = {}  # a volume without the file holds no tasks
    assert await legacy.copy_from_volume(app, a["pid"], "refund-helper", kind="tasks") is (
        legacy.NOTHING
    )
    await a["c"].aclose()


async def test_has_deployed_rows_sees_tasks(app, fake_target):
    async with template_tasks() as t:
        await t.task("succeeded")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    assert not await legacy.has_deployed_rows(app, a["pid"])
    await _copy(app, a)
    assert await legacy.has_deployed_rows(app, a["pid"])
    await a["c"].aclose()


async def test_later_delivery_attempts_of_an_ended_task_are_copied(app, fake_target):
    async with template_tasks() as t:
        done = await t.task("succeeded", webhook_url=HOOK, delivered=500)
        a = await legacy_task_agent(app, fake_target, t.bytes())
        await _copy(app, a)
        await t.delivery(done, "succeeded", 2, 503)
        put_db(fake_target, t.bytes())
        await _copy(app, a, update=False)
        await t.delivery(done, "succeeded", 3, 200)
        put_db(fake_target, t.bytes())
        await _copy(app, a)
    rows = await native_store(app, a["pid"]).deliveries(done)
    assert [(d.attempt, d.status_code) for d in rows] == [(1, 500), (2, 503), (3, 200)]
    await _copy(app, a)
    assert len(await native_store(app, a["pid"]).deliveries(done)) == 3
    await a["c"].aclose()
