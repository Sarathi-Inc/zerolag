"""Feedback sync: read deployed agents' feedback, write statuses back, save a preference."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select
from test_case_runs import Judge
from test_generate_build import _login, _project

from zerolag.feedback import sorter, store, sync
from zerolag.feedback.models import FeedbackItem, FeedbackSync
from zerolag.runtime import activity, agents
from zerolag.runtime.models import AgentRuntime

CASE = {
    "example": 0,
    "input": "Where is my order?",
    "checks": [{"kind": "judge", "rubric": "Asks for the order number first."}],
}
FIX = {"label": "fix", "reason": "It should ask for the order number.", "case": CASE}
BASE = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
MEMORY = {"remember": ["Preferences"], "retentionDays": 90}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


class Agent:
    """A fake deployed agent: a feed, the statuses it was sent, the memories it was given."""

    def __init__(self) -> None:
        self.feed: list[dict] = []
        self.statuses: dict[str, dict] = {}
        self.memories: list[tuple[str, dict]] = []
        self.no_feedback = False
        self.fail_put = False
        self.memory_status = 201
        self.reads: list[dict] = []
        self.put_delay = 0.0
        self.active = 0
        self.max_active = 0
        self.put_log: list[str] = []
        self.memory_code: int | None = None
        self.gone: set[str] = set()  # feedback ids the agent no longer has (a user erased them)

    def add(self, fid, seconds, rating="up", user="u1", correction=None, run="run_1"):
        item = {
            "id": fid,
            "runId": run,
            "userId": user,
            "rating": rating,
            "correction": correction,
            "status": "received",
            "createdAt": (BASE + timedelta(seconds=seconds)).isoformat(),
            "updatedAt": (BASE + timedelta(seconds=seconds)).isoformat(),
            "run": {"input": "Where is my order?", "output": "Shipped.", "conversationId": None},
            "history": [],
        }
        self.feed = [i for i in self.feed if i["id"] != fid] + [item]
        return item

    def page(self, params):
        self.reads.append(dict(params))
        since = params.get("since")
        rows = sorted(self.feed, key=sync._cursor_of)
        if since:
            rows = [r for r in rows if sync._cursor_of(r) > since]
        limit = int(params["limit"])
        more = len(rows) > limit
        rows = rows[:limit]
        return {"items": rows, "next": sync._cursor_of(rows[-1]) if more else None}


@pytest.fixture
def fleet(monkeypatch):
    """Fake agents by project id; `contacted` lists every container asked anything."""

    class Fleet(dict):
        contacted: list[str]

    agents_by_pid = Fleet()
    agents_by_pid.contacted = contacted = []

    async def deployed(app, pid):
        if pid not in agents_by_pid:
            return None
        return activity._Source("deployed", pid, "key-" + pid, ["key-" + pid])

    async def read(app, src, path, params=None):
        contacted.append(src.container)
        fake = agents_by_pid[src.container]
        assert path == "/v1/feedback"
        if fake.no_feedback:
            return 404, None
        return 200, fake.page(params or {})

    async def call(app, name, key, method, path, body=None, headers=None):
        contacted.append(name)
        fake = agents_by_pid[name]
        if method == "PUT":
            if path.rsplit("/", 2)[-2] in fake.gone:
                return httpx.Response(404)
            if fake.fail_put:
                raise httpx.ConnectError("down")
            fake.active += 1
            fake.max_active = max(fake.max_active, fake.active)
            try:
                await asyncio.sleep(fake.put_delay)
                fake.put_log.append(body["status"])
                fake.statuses[path.rsplit("/", 2)[-2]] = body
            finally:
                fake.active -= 1
            return httpx.Response(204)
        fake.memories.append((path, body))
        return httpx.Response(fake.memory_status)

    monkeypatch.setattr(activity, "deployed_source", deployed)
    monkeypatch.setattr(activity, "_read", read)
    monkeypatch.setattr(agents, "call_agent", call)
    return agents_by_pid


async def _deployed_project(app, oid, fleet, agent=None, **over):
    pid = await _project(app, oid, status="ready", **over)
    async with app.state.sessionmaker() as s:
        s.add(
            AgentRuntime(
                project_id=pid,
                owner_id=oid,
                slug="a-" + pid[-8:].lower(),
                deployed_status="running",
                agent_key_hash="h",
            )
        )
        await s.commit()
    agent = agent or Agent()
    fleet[pid] = agent
    return pid, agent


async def _items(app, pid):
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(FeedbackItem).where(FeedbackItem.project_id == pid).order_by(FeedbackItem.id)
        )
        return list(rows)


async def _item(app, pid, fid):
    return next(i for i in await _items(app, pid) if i.agent_feedback_id == fid)


async def test_two_pages_are_read_and_the_cursor_advances(app, fleet, monkeypatch):
    monkeypatch.setattr(sync, "PAGE_LIMIT", 2)
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    for n in range(3):
        agent.add(f"fbk_{n}", n, run=f"run_{n}")
    assert await sync.sync_project(app, pid) == 3
    assert len(agent.reads) == 2 and agent.reads[1]["since"].endswith("|fbk_1")
    items = await _items(app, pid)
    assert {i.agent_feedback_id for i in items} == {"fbk_0", "fbk_1", "fbk_2"}
    assert {i.source for i in items} == {"caller"}
    async with app.state.sessionmaker() as s:
        row = await s.get(FeedbackSync, pid)
    assert row.cursor == sync._cursor_of(agent.feed[2])
    out = store.item_json(items[0], app.state.settings)
    assert out["input"] == "Where is my order?" and out["hasUser"] is True


async def test_a_repeated_sync_makes_no_duplicates(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0)
    assert await sync.sync_project(app, pid) == 1
    assert await sync.sync_project(app, pid) == 0  # re-read through the overlap, no change
    assert len(await _items(app, pid)) == 1
    assert agent.reads[1]["since"].endswith("|0")  # starts just before the cursor, any id


async def test_the_overlap_catches_a_late_commit(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 5)
    await sync.sync_project(app, pid)
    agent.add("fbk_late", 3, run="run_2")  # committed after the cursor passed its time
    assert await sync.sync_project(app, pid) == 1
    assert len(await _items(app, pid)) == 2


async def test_thumbs_down_is_sorted_and_a_rating_change_keeps_the_draft(app, fleet):
    app.state.assistant_model_caller = Judge(FIX)
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0, rating="down", correction="Ask for the number.")
    agent.add("fbk_b", 1, rating="up", run="run_2")
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    a, b = await _item(app, pid, "fbk_a"), await _item(app, pid, "fbk_b")
    assert (a.label, a.status) == ("fix", "case_waiting") and a.draft_ciphertext
    assert (b.label, b.status) == ("unlabelled", "received")  # a thumbs-up isn't sorted
    agent.add("fbk_a", 10, rating="up", correction=None)
    assert await sync.sync_project(app, pid) == 1
    await sorter.wait_idle()
    a = await _item(app, pid, "fbk_a")
    assert a.rating == "up" and a.draft_ciphertext and a.status == "case_waiting"
    assert store.content_of(a, app.state.settings)["correction"] is None


async def test_up_to_down_is_sorted(app, fleet):
    judge = Judge(FIX)
    app.state.assistant_model_caller = judge
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0, rating="up")
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    assert not judge.calls
    agent.add("fbk_a", 10, rating="down")
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    assert len(judge.calls) == 1
    assert (await _item(app, pid, "fbk_a")).label == "fix"


async def test_an_agent_without_feedback_is_skipped_while_another_syncs(app, fleet):
    _c, oid = await _login(app)
    old, old_agent = await _deployed_project(app, oid, fleet)
    old_agent.no_feedback = True
    new, new_agent = await _deployed_project(app, oid, fleet)
    new_agent.add("fbk_a", 0)
    assert await sync.sync_project(app, old) == 0
    await sync.run_sync(app, datetime.now(UTC))
    assert await _items(app, old) == []
    assert len(await _items(app, new)) == 1


async def test_statuses_are_written_back_and_a_failed_push_is_retried(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0)
    await sync.sync_project(app, pid)
    item = await _item(app, pid, "fbk_a")
    agent.fail_put = True
    async with app.state.sessionmaker() as s:
        row = await s.get(FeedbackItem, item.id)
        store.set_status(row, "dismissed", "Not needed.")
        await s.commit()
    assert await store.write_back(app, item.id) is False
    assert agent.statuses == {} and (await _item(app, pid, "fbk_a")).pushed_status is None
    agent.fail_put = False
    await sync.sync_project(app, pid)  # the next sync re-sends it
    assert agent.statuses == {"fbk_a": {"status": "dismissed", "note": "Not needed."}}
    assert (await _item(app, pid, "fbk_a")).pushed_status == "dismissed"
    # the agent's feed now shows the item again (its status write moved it): nothing changes
    agent.add("fbk_a", 30)
    agent.feed[0]["status"] = "dismissed"
    before = await _item(app, pid, "fbk_a")
    assert await sync.sync_project(app, pid) == 0
    after = await _item(app, pid, "fbk_a")
    assert (after.status, after.pushed_status, after.label) == (
        "dismissed",
        "dismissed",
        before.label,
    )
    # a successful write-back sends at once
    async with app.state.sessionmaker() as s:
        store.set_status(await s.get(FeedbackItem, item.id), "duplicate")
        await s.commit()
    assert await store.write_back(app, item.id) is True
    assert agent.statuses["fbk_a"]["status"] == "duplicate"


async def test_owner_items_are_never_written_back(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    async with app.state.sessionmaker() as s:
        owner = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source="owner",
            run_id="r",
            rating="up",
            content_ciphertext="x",
            status="dismissed",
        )
        s.add(owner)
        await s.commit()
        owner_id = owner.id
    await sync.sync_project(app, pid)
    assert await store.write_back(app, owner_id) is True
    assert agent.statuses == {}


async def test_task_agents_and_undeployed_agents_are_never_contacted(app, fleet):
    _c, oid = await _login(app)
    task, task_agent = await _deployed_project(
        app, oid, fleet, template="task", task={"shape": "research"}, tools=["calculator"]
    )
    task_agent.add("fbk_a", 0)
    undeployed = await _project(app, oid, status="ready")  # no runtime at all
    stopped = await _project(app, oid, status="ready")
    async with app.state.sessionmaker() as s:
        s.add(AgentRuntime(project_id=stopped, owner_id=oid, slug="stp", deployed_status="stopped"))
        await s.commit()
    await sync.run_sync(app, datetime.now(UTC))
    assert fleet.contacted == [] and await _items(app, task) == []
    assert await sync.sync_project(app, undeployed) == 0 and fleet.contacted == []


async def _caller_item(app, pid, oid, **content):
    base = {"correction": "Keep answers short.", "input": "i", "output": "o", "history": [],
            "userId": "u 1"}  # fmt: skip
    base.update(content)
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source="caller",
            agent_feedback_id="fbk_a",
            run_id="r",
            rating="down",
            content_ciphertext=store.seal_content(base, app.state.settings),
            label_reason="They like short answers.",
        )
        s.add(item)
        await s.commit()
        return item.id


async def test_save_preference_posts_to_the_user_memory(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet, memory=MEMORY)
    iid = await _caller_item(app, pid, oid)
    async with app.state.sessionmaker() as s:
        await sync.save_preference(app, s, await s.get(FeedbackItem, iid))
    assert agent.memories == [("/v1/users/u%201/memory", {"text": "Keep answers short."})]
    iid2 = await _caller_item_no_correction(app, pid, oid)
    async with app.state.sessionmaker() as s:
        await sync.save_preference(app, s, await s.get(FeedbackItem, iid2))
    assert agent.memories[1][1] == {"text": "They like short answers."}


async def _caller_item_no_correction(app, pid, oid):
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source="caller",
            agent_feedback_id="fbk_b",
            run_id="r2",
            rating="down",
            content_ciphertext=store.seal_content(
                {"correction": None, "input": "i", "output": "o", "history": [], "userId": "u1"},
                app.state.settings,
            ),
            label_reason="They like short answers.",
        )
        s.add(item)
        await s.commit()
        return item.id


async def _refused(app, iid):
    async with app.state.sessionmaker() as s:
        with pytest.raises(HTTPException) as e:
            await sync.save_preference(app, s, await s.get(FeedbackItem, iid))
    return e.value


async def test_save_preference_is_refused_without_memory_or_for_io(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)  # a chat agent without memory
    e = await _refused(app, await _caller_item(app, pid, oid))
    assert (e.status_code, e.detail) == (409, sync.NO_PREFERENCE)
    io, io_agent = await _deployed_project(app, oid, fleet, template="io", memory=None)
    e = await _refused(app, await _caller_item(app, io, oid))
    assert (e.status_code, e.detail) == (409, sync.NO_PREFERENCE)
    assert agent.memories == [] and io_agent.memories == []


async def test_save_preference_needs_a_user_and_maps_the_agents_refusal(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet, memory=MEMORY)
    e = await _refused(app, await _caller_item(app, pid, oid, userId=None))
    assert (e.status_code, e.detail) == (409, sync.NO_PREFERENCE)
    agent.memory_status = 409  # the agent refuses
    pid2, agent2 = await _deployed_project(app, oid, fleet, memory=MEMORY)
    agent2.memory_status = 409
    e = await _refused(app, await _caller_item(app, pid2, oid))
    assert (e.status_code, e.detail) == (409, sync.NO_PREFERENCE)


async def test_concurrent_pushes_for_one_item_serialise_and_end_newest(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0)
    await sync.sync_project(app, pid)
    item = await _item(app, pid, "fbk_a")
    agent.put_delay = 0.05
    async with app.state.sessionmaker() as s:
        store.set_status(await s.get(FeedbackItem, item.id), "case_waiting")
        await s.commit()
    first = asyncio.create_task(store.write_back(app, item.id))
    await asyncio.sleep(0.02)  # the first PUT is in flight
    async with app.state.sessionmaker() as s:
        store.set_status(await s.get(FeedbackItem, item.id), "dismissed")
        await s.commit()
    second = asyncio.create_task(store.write_back(app, item.id))
    src = activity._Source("deployed", pid, "key-" + pid, [])
    tick = asyncio.create_task(sync._push_pending(app, src, pid))
    assert await asyncio.gather(first, second, tick) == [True, True, None]
    assert agent.max_active == 1  # never two PUTs at once for the item
    assert agent.put_log[-1] == "dismissed" and agent.statuses["fbk_a"]["status"] == "dismissed"
    done = await _item(app, pid, "fbk_a")
    assert done.pushed_status == "dismissed" == done.status


async def test_the_cursor_never_moves_backwards(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 50)
    await sync.sync_project(app, pid)
    async with app.state.sessionmaker() as s:
        before = (await s.get(FeedbackSync, pid)).cursor
    agent.add("fbk_a", 55)
    agent.add("fbk_b", 52, run="run_2")  # within the overlap, older than the cursor
    agent.feed = [i for i in agent.feed if i["id"] == "fbk_b"]
    await sync.sync_project(app, pid)
    async with app.state.sessionmaker() as s:
        assert (await s.get(FeedbackSync, pid)).cursor >= before


async def test_save_preference_says_when_the_key_was_refused(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet, memory=MEMORY)
    agent.memory_status = 401
    e = await _refused(app, await _caller_item(app, pid, oid))
    assert (e.status_code, e.detail) == (502, sync.KEY_REFUSED)


def _reset_by_rerate(agent, fid, seconds, **over):
    """What the package does when a user rates again: new time, status back to received."""
    agent.add(fid, seconds, **over)


async def test_a_rerate_that_reset_the_agents_status_is_pushed_again(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0, rating="up")
    await sync.sync_project(app, pid)
    item = await _item(app, pid, "fbk_a")
    async with app.state.sessionmaker() as s:
        store.set_status(await s.get(FeedbackItem, item.id), "dismissed", "No.")
        await s.commit()
    await store.write_back(app, item.id)
    assert agent.statuses["fbk_a"]["status"] == "dismissed"
    agent.statuses.clear()
    # same rating, same correction, but the agent reset its status to received
    _reset_by_rerate(agent, "fbk_a", 20, rating="up")
    await sync.sync_project(app, pid)
    assert agent.statuses == {"fbk_a": {"status": "dismissed", "note": "No."}}
    assert (await _item(app, pid, "fbk_a")).pushed_status == "dismissed"


async def test_down_to_down_with_a_new_correction_is_sorted_again_and_repushed(app, fleet):
    judge = Judge(FIX)
    app.state.assistant_model_caller = judge
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0, rating="down", correction="One.")
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    assert (await _item(app, pid, "fbk_a")).status == "case_waiting"
    assert agent.statuses["fbk_a"]["status"] == "case_waiting"
    agent.statuses.clear()
    judge.reply = {"label": "preference", "reason": "taste"}
    agent.add("fbk_a", 20, rating="down", correction="Two.")  # status reset to received
    assert await sync.sync_project(app, pid) == 1
    await sorter.wait_idle()
    a = await _item(app, pid, "fbk_a")
    assert (a.label, a.status, a.draft_ciphertext) == ("preference", "preference", None)
    assert len(judge.calls) == 2
    assert agent.statuses["fbk_a"]["status"] == "preference"
    assert a.pushed_status == "preference"


async def test_an_agent_404_marks_the_item_gone_and_it_is_never_pushed_again(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0)
    await sync.sync_project(app, pid)
    item = await _item(app, pid, "fbk_a")
    agent.gone.add("fbk_a")
    async with app.state.sessionmaker() as s:
        store.set_status(await s.get(FeedbackItem, item.id), "dismissed")
        await s.commit()
    assert await store.write_back(app, item.id) is True
    gone = await _item(app, pid, "fbk_a")
    content = store.content_of(gone, app.state.settings)
    assert "userId" not in content and content["gone"] is True
    assert gone.status_note == "Deleted from the agent." and gone.pushed_status == "dismissed"
    out = store.item_json(gone, app.state.settings)
    assert "userId" not in out and out["hasUser"] is False
    assert out["input"] == "Where is my order?"  # Zerolag keeps its sealed copy
    agent.gone.clear()
    agent.reads.clear()
    async with app.state.sessionmaker() as s:
        store.set_status(await s.get(FeedbackItem, item.id), "duplicate")
        await s.commit()
    await sync.sync_project(app, pid)
    assert agent.statuses == {}  # never pushed again, even after a status change


async def test_save_preference_checks_the_agent_still_has_the_item(app, fleet):
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet, memory=MEMORY)
    iid = await _caller_item(app, pid, oid)
    agent.gone.add("fbk_a")
    e = await _refused(app, iid)
    assert (e.status_code, e.detail) == (409, "This user's feedback was deleted from the agent.")
    assert agent.memories == []
    async with app.state.sessionmaker() as s:
        row = await s.get(FeedbackItem, iid)
        assert row.status_note == "Deleted from the agent."
        assert store.content_of(row, app.state.settings).get("userId") is None
    agent.gone.clear()  # a later try is still refused: the item is marked
    e = await _refused(app, iid)
    assert e.status_code == 409 and e.detail == store.GONE and agent.memories == []


async def test_unlabelled_thumbs_down_items_are_retried_by_the_tick(app, fleet, monkeypatch):
    judge = Judge(FIX)
    app.state.assistant_model_caller = judge
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0, rating="down")
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    async with app.state.sessionmaker() as s:  # the sorter was down: nothing labelled it
        store.reset_unsorted(await s.get(FeedbackItem, (await _item(app, pid, "fbk_a")).id))
        await s.commit()
    calls = len(judge.calls)
    monkeypatch.setattr(sync, "_cap_message", _async_value("capped"))
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    assert len(judge.calls) == calls and (await _item(app, pid, "fbk_a")).label == "unlabelled"
    monkeypatch.setattr(sync, "_cap_message", _async_value(None))
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    assert (await _item(app, pid, "fbk_a")).label == "fix"
    assert len(judge.calls) == calls + 1


def _async_value(value):
    async def f(app, owner_id):
        return value

    return f


async def test_a_new_import_keeps_the_feed_status_and_is_not_sorted(app, fleet):
    judge = Judge(FIX)
    app.state.assistant_model_caller = judge
    _c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet)
    agent.add("fbk_a", 0, rating="down")
    agent.feed[0]["status"] = "dismissed"
    await sync.sync_project(app, pid)
    await sorter.wait_idle()
    a = await _item(app, pid, "fbk_a")
    assert (a.status, a.pushed_status, a.label) == ("dismissed", "dismissed", "unlabelled")
    assert judge.calls == [] and agent.statuses == {}


async def _unsorted_item(app, project_id: str, owner_id: str) -> str:
    """A thumbs-down item on a project, as a run the sorter never labelled."""
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(
            project_id=project_id,
            owner_id=owner_id,
            source="owner",
            origin="chat",
            run_id="asj_x",
            rating="down",
            content_ciphertext=store.seal_content(
                {"correction": "Ask for the order number first.", "input": "Where is my order?",
                 "output": "Shipped.", "userId": None},
                app.state.settings,
            ),
        )  # fmt: skip
        s.add(item)
        await s.commit()
        return item.id


async def test_an_ai_employees_unlabelled_items_are_retried_by_the_tick(app, fleet):
    # AI employees are never deployed, so the deployed-agent sync never visited them: an item
    # the sorter couldn't label stayed unlabelled for good.
    from test_handoffs_members import _employee

    judge = Judge(FIX)
    app.state.assistant_model_caller = judge
    _c, oid = await _login(app)
    async with app.state.sessionmaker() as s:
        from zerolag.accounts.models import User

        owner = await s.get(User, oid)
        pid = await _employee(s, owner, title="Helper")
        await s.commit()
    iid = await _unsorted_item(app, pid, oid)
    await sync.run_sync(app, datetime.now(UTC))
    await sorter.wait_idle()
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, iid)
    assert item.label != "unlabelled"
    assert len(judge.calls) == 1
    assert pid not in fleet.contacted  # nothing was asked of an agent container


async def test_an_undeployed_agents_unlabelled_items_are_retried_too(app, fleet):
    judge = Judge(FIX)
    app.state.assistant_model_caller = judge
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    iid = await _unsorted_item(app, pid, oid)
    await sync.run_sync(app, datetime.now(UTC))
    await sorter.wait_idle()
    async with app.state.sessionmaker() as s:
        assert (await s.get(FeedbackItem, iid)).label == "fix"
