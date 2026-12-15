"""Helper mode, Task 3: a collaborator tests an AI employee in their own conversation.

The helper thread is owned by the owner's account and marked with the collaborator; its jobs
run as the owner with the collaborator as the actor, recall none of the owner's memories,
write nothing to memory or the history index, get no browser tools, and hold knowledge
writes for the owner's approval. The owner reads it but never posts in it."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import Script
from test_employees import _employee, _plan
from test_memory_jobs import FACT, FINAL, _add_fact, _ended, _memories, _remember

from zerolag.assistant import runtime as jobs
from zerolag.assistant import tools as brain
from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantStep, AssistantThread
from zerolag.browser import tools as browser_tools
from zerolag.config import Settings
from zerolag.connections import approvals as svc
from zerolag.employees import spec as employee_spec
from zerolag.employees import tools as et
from zerolag.employees.models import Employee
from zerolag.employees.plan import EmployeePlan
from zerolag.employees.prompt import system_prompt
from zerolag.memory import history, store
from zerolag.memory import tools as memory_tools
from zerolag.memory.embed import embed_text
from zerolag.memory.models import HistoryEntry
from zerolag.proxy.tokens import ModelToken

DBOS_DB = side_db("zerolag_dbos_test_helper_threads")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
PW = "correct-horse-battery"
HELPER_SECTION = (
    "# This chat\nA collaborator is testing you on the owner's behalf. You don't know anything "
    "the owner told you before, and actions in the owner's apps wait for the owner to approve."
)
OWNERS_TEST_CHAT = "This is a collaborator's test conversation."
TOPIC = "zeppelin invoices Hamburg"


@pytest.fixture(scope="module", autouse=True)
def _fresh_dbos_database():
    async def drop() -> None:
        admin = make_url(TEST_DB_URL).set(database="postgres")
        engine = create_async_engine(admin, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{DBOS_DB}" WITH (FORCE)'))
        await engine.dispose()

    asyncio.run(drop())


@pytest.fixture
def settings(settings: Settings, tmp_path) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
            "knowledge_dir": tmp_path / "k",
        }
    )


@pytest_asyncio.fixture
async def mapp(app):
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    return app


@pytest_asyncio.fixture
async def running(mapp) -> AsyncIterator:
    await jobs.launch(mapp, **FAST)
    yield mapp
    await jobs.shutdown()


_n = 0


async def _client(app, email: str | None = None) -> tuple[httpx.AsyncClient, str]:
    global _n
    _n += 1
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post(
        "/api/auth/signup", json={"email": email or f"user{_n}@example.com", "password": PW}
    )
    assert r.status_code == 201, r.text
    return c, (await c.get("/api/auth/me")).json()["id"]


async def _join(app, owner: httpx.AsyncClient, pid: str) -> tuple[httpx.AsyncClient, str]:
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    assert r.status_code == 201, r.text
    token = r.json()["url"].rsplit("/", 1)[1]
    helper, hid = await _client(app)
    seen = (await helper.post("/api/invites/preview", json={"token": token})).json()
    assert seen["state"] == "ok", seen
    r = await helper.post("/api/invites/accept", json={"token": token})
    assert (r.status_code, r.json()) == (200, {"projectId": pid})
    return helper, hid


async def _shared(app, plan: dict | None = None) -> dict:
    owner, oid = await _client(app)
    employee = await _employee(app, oid, plan)
    helper, hid = await _join(app, owner, employee.project_id)
    return {
        "owner": owner,
        "oid": oid,
        "helper": helper,
        "hid": hid,
        "pid": employee.project_id,
        "employee": employee,
    }


async def _helper_thread(s: dict) -> str:
    r = await s["helper"].get(f"/api/employees/{s['pid']}/helper-thread")
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _row(app, model, key):
    async with app.state.sessionmaker() as db:
        return await db.get(model, key)


async def _job_on(app, thread: AssistantThread, status: str = "running", actor=None) -> str:
    async with app.state.sessionmaker() as db:
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=thread.owner_id,
            agent_id=thread.agent_id,
            kind=employee_spec.KIND,
            status=status,
            model="m",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
            actor_user_id=actor,
        )
        db.add(job)
        await db.commit()
        return job.id


def _ctx(app, thread: AssistantThread, job_id: str = "asj_none") -> jobs.JobContext:
    return jobs.JobContext(
        app, job_id, thread.owner_id, thread.id, thread.agent_id, employee_spec.KIND
    )


# --- sharing an AI employee ------------------------------------------------------------------


async def test_an_employee_can_be_shared(mapp):
    s = await _shared(mapp)
    r = await s["helper"].get(f"/api/projects/{s['pid']}")
    assert r.status_code == 200, r.text


# --- the helper thread -----------------------------------------------------------------------


async def test_collaborator_opens_their_own_helper_thread_once(mapp):
    s = await _shared(mapp)
    first = (await s["helper"].get(f"/api/employees/{s['pid']}/helper-thread")).json()
    assert first["id"] == first["threadId"]
    assert first["messages"] == [] and first["job"] is None
    again = await _helper_thread(s)
    assert again == first["id"]
    row = await _row(mapp, AssistantThread, again)
    assert (row.owner_id, row.helper_user_id, row.agent_id) == (s["oid"], s["hid"], s["pid"])
    assert row.routine_id is None and row.outside is False and row.archived_at is None
    # the owner's own chat thread is untouched
    owner_chat = (await s["owner"].get(f"/api/employees/{s['employee'].id}/thread")).json()
    assert owner_chat["id"] == s["employee"].chat_thread_id != again
    employee = await _row(mapp, Employee, s["employee"].id)
    assert employee.chat_thread_id == s["employee"].chat_thread_id


async def test_one_live_helper_thread_per_collaborator(mapp):
    s = await _shared(mapp)
    await _helper_thread(s)
    async with mapp.state.sessionmaker() as db:
        db.add(AssistantThread(owner_id=s["oid"], agent_id=s["pid"], helper_user_id=s["hid"]))
        with pytest.raises(IntegrityError):
            await db.commit()


async def test_collaborator_sees_the_summary_without_the_owners_chat(mapp):
    s = await _shared(mapp)
    r = await s["helper"].get(f"/api/employees/{s['pid']}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["agent_id"] == s["pid"] and body["id"] == s["employee"].id
    assert body["chat_thread_id"] is None
    assert body["routines"] == [] and body["runs"] == []
    assert (await s["helper"].get("/api/employees")).json() == {"employees": []}
    # the owner's summary is unchanged
    own = (await s["owner"].get(f"/api/employees/{s['employee'].id}")).json()
    assert own["chat_thread_id"] == s["employee"].chat_thread_id


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", "/thread"),
        ("POST", "/thread/new"),
        ("POST", "/pause"),
        ("POST", "/resume"),
    ],
)
async def test_owner_only_employee_routes_stay_the_owners(mapp, method, suffix):
    s = await _shared(mapp)
    for key in (s["employee"].id, s["pid"]):
        r = await s["helper"].request(method, f"/api/employees/{key}{suffix}", json={})
        assert r.status_code == 404, (key, r.text)
    employee = await _row(mapp, Employee, s["employee"].id)
    assert employee.status == "active"
    assert employee.chat_thread_id == s["employee"].chat_thread_id


async def test_collaborator_cannot_reach_the_owners_threads(mapp):
    s = await _shared(mapp)
    tid = s["employee"].chat_thread_id
    assert (await s["helper"].get(f"/api/assistant/threads/{tid}")).status_code == 404
    assert (await s["helper"].get(f"/api/assistant/threads/{tid}/events")).status_code == 404
    r = await s["helper"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "hi"})
    assert r.status_code == 404
    owner_job = await _job_on(mapp, await _row(mapp, AssistantThread, tid))
    assert (await s["helper"].get(f"/api/assistant/jobs/{owner_job}/steps")).status_code == 404
    r = await s["helper"].post(f"/api/assistant/jobs/{owner_job}/stop", json={})
    assert r.status_code == 404
    assert (await _row(mapp, AssistantJob, owner_job)).stop_requested is False
    # their own Delegate is their own: the owner's threads never show there
    listed = (await s["helper"].get("/api/assistant/threads")).json()
    assert listed["threads"] == []


async def test_a_stranger_gets_404(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    stranger, _ = await _client(mapp)
    for path in (
        f"/api/employees/{s['pid']}/helper-thread",
        f"/api/employees/{s['pid']}",
        f"/api/employees/{s['pid']}/helper-threads",
    ):
        r = await stranger.get(path)
        assert r.status_code == 404, (path, r.text)
    r = await stranger.post(f"/api/employees/{s['pid']}/helper-thread/new", json={})
    assert r.status_code == 404
    assert (await stranger.get(f"/api/assistant/threads/{tid}")).status_code == 404
    r = await stranger.post(f"/api/assistant/threads/{tid}/messages", json={"message": "hi"})
    assert r.status_code == 404


async def test_owner_reads_a_helper_thread_but_cannot_post(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    assert (await s["owner"].get(f"/api/assistant/threads/{tid}")).status_code == 200
    assert (await s["owner"].get(f"/api/assistant/threads/{tid}/events")).status_code == 200
    r = await s["owner"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "hi"})
    assert (r.status_code, r.json()) == (409, {"detail": OWNERS_TEST_CHAT})
    async with mapp.state.sessionmaker() as db:
        assert (
            await db.scalars(select(AssistantMessage).where(AssistantMessage.thread_id == tid))
        ).all() == []
    # the owner's Delegate list never shows it
    listed = (await s["owner"].get("/api/assistant/threads")).json()
    assert tid not in [t["id"] for t in listed["threads"]]
    # and the owner has no helper thread of their own
    r = await s["owner"].get(f"/api/employees/{s['pid']}/helper-thread")
    assert r.status_code == 404


async def test_owner_lists_collaborators_test_conversations(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    r = await s["owner"].get(f"/api/employees/{s['pid']}/helper-threads")
    assert r.status_code == 200, r.text
    (row,) = r.json()
    assert set(row) == {"threadId", "helperEmail", "updatedAt", "archived"}
    helper_email = (await s["helper"].get("/api/auth/me")).json()["email"]
    assert (row["threadId"], row["helperEmail"], row["archived"]) == (tid, helper_email, False)
    r = await s["helper"].get(f"/api/employees/{s['pid']}/helper-threads")
    assert (r.status_code, r.json()) == (403, {"detail": "Only the agent's owner can do that."})


async def test_new_helper_conversation_archives_the_old_one(mapp):
    s = await _shared(mapp)
    old = await _helper_thread(s)
    r = await s["helper"].post(f"/api/employees/{s['pid']}/helper-thread/new", json={})
    assert r.status_code == 201, r.text
    new = r.json()["id"]
    assert new != old
    assert (await _row(mapp, AssistantThread, old)).archived_at is not None
    row = await _row(mapp, AssistantThread, new)
    assert (row.owner_id, row.helper_user_id, row.agent_id) == (s["oid"], s["hid"], s["pid"])
    assert row.routine_id is None and row.outside is False
    assert await _helper_thread(s) == new
    r = await s["helper"].post(f"/api/assistant/threads/{old}/messages", json={"message": "hi"})
    assert r.status_code == 409
    listed = (await s["owner"].get(f"/api/employees/{s['pid']}/helper-threads")).json()
    assert {(x["threadId"], x["archived"]) for x in listed} == {(old, True), (new, False)}
    # busy: a running job blocks a new conversation
    await _job_on(mapp, row, actor=s["hid"])
    r = await s["helper"].post(f"/api/employees/{s['pid']}/helper-thread/new", json={})
    assert r.status_code == 409


async def test_removed_collaborator_loses_their_thread_owner_keeps_it(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    r = await s["owner"].delete(f"/api/projects/{s['pid']}/collaborators/{s['hid']}")
    assert r.status_code in (200, 204), r.text
    assert (await s["helper"].get(f"/api/assistant/threads/{tid}")).json() == {
        "detail": "That wasn't found."
    }
    r = await s["helper"].get(f"/api/employees/{s['pid']}/helper-thread")
    assert (r.status_code, r.json()) == (404, {"detail": "That wasn't found."})
    r = await s["helper"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "hi"})
    assert r.status_code == 404
    assert (await s["owner"].get(f"/api/assistant/threads/{tid}")).status_code == 200
    listed = (await s["owner"].get(f"/api/employees/{s['pid']}/helper-threads")).json()
    assert [x["threadId"] for x in listed] == [tid]


# --- a helper job --------------------------------------------------------------------------


async def test_helper_message_runs_as_the_owner_without_memory(running):
    app = running
    model = Script(app, [FINAL])
    s = await _shared(app)
    await _add_fact(app, s["oid"])
    tid = await _helper_thread(s)
    r = await s["helper"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "Hi"})
    assert r.status_code == 200, r.text
    job = await _ended(app, r.json()["job_id"])
    assert job.status == "done", job.error
    assert (job.owner_id, job.actor_user_id, job.agent_id) == (s["oid"], s["hid"], s["pid"])
    token = await _row(app, ModelToken, job.token_id)
    assert (token.owner_id, token.actor_user_id, token.agent_id) == (
        s["oid"],
        s["hid"],
        s["pid"],
    )
    system, tools = model.systems[0], model.tools[0]
    assert "# About this person" not in system and FACT not in system
    assert HELPER_SECTION in system
    assert "The person is chatting with you." not in system
    assert not set(memory_tools.NAMES) & set(tools)
    # the helper follows their job; the owner reads it too
    for c in (s["helper"], s["owner"]):
        assert (await c.get(f"/api/assistant/jobs/{job.id}/steps")).status_code == 200
        seen = (await c.get(f"/api/assistant/threads/{tid}")).json()
        assert [m["role"] for m in seen["messages"]][:1] == ["user"]


async def test_owners_chat_keeps_memory_control(running):
    app = running
    model = Script(app, [FINAL])
    s = await _shared(app)
    await _add_fact(app, s["oid"])
    tid = s["employee"].chat_thread_id
    r = await s["owner"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "Hi"})
    assert r.status_code == 200, r.text
    job = await _ended(app, r.json()["job_id"])
    assert job.status == "done" and job.actor_user_id is None
    assert "# About this person" in model.systems[0] and FACT in model.systems[0]
    assert HELPER_SECTION not in model.systems[0]


async def test_a_helper_job_that_tries_to_remember_saves_nothing(running):
    app = running
    Script(app, [_remember()], [FINAL])
    s = await _shared(app)
    tid = await _helper_thread(s)
    r = await s["helper"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "Hi"})
    assert (await _ended(app, r.json()["job_id"])).status == "done"
    assert await _memories(app, s["oid"]) == []


async def test_helper_can_stop_their_job(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    job_id = await _job_on(mapp, await _row(mapp, AssistantThread, tid), actor=s["hid"])
    r = await s["helper"].post(f"/api/assistant/jobs/{job_id}/stop", json={})
    assert r.status_code == 204, r.text
    assert (await _row(mapp, AssistantJob, job_id)).stop_requested is True


async def test_memory_tools_refuse_in_a_helper_thread(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    thread = await _row(mapp, AssistantThread, tid)
    job_id = await _job_on(mapp, thread, actor=s["hid"])
    ctx = _ctx(mapp, thread, job_id)
    assert await memory_tools.prompt_additions(ctx) == ""
    for tool in memory_tools.memory_tools(ctx):
        if tool.name == memory_tools.REMEMBER:
            out = await tool.run(ctx, _remember()["input"])
            assert out.result == {"ok": False, "error": store.MEMORY_OFF}
    assert await _memories(mapp, s["oid"]) == []


async def test_helper_spec_has_no_browser_tools(mapp, monkeypatch):
    monkeypatch.setattr(brain.browser_runs, "enabled", lambda app: True)
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    helper_thread = await _row(mapp, AssistantThread, tid)
    owner_thread = await _row(mapp, AssistantThread, s["employee"].chat_thread_id)
    owner_names = {t.name for t in (await employee_spec.build(_ctx(mapp, owner_thread))).tools}
    assert set(browser_tools.NAMES) <= owner_names  # the control
    spec = await employee_spec.build(_ctx(mapp, helper_thread))
    assert not set(browser_tools.NAMES) & {t.name for t in spec.tools}
    assert HELPER_SECTION in spec.system_prompt


def test_system_prompt_helper_flag():
    plan = EmployeePlan.model_validate(_plan())
    assert HELPER_SECTION in system_prompt(plan, helper=True)
    assert HELPER_SECTION not in system_prompt(plan)


async def test_helper_knowledge_write_waits_for_approval(mapp, kdb):
    s = await _shared(mapp, _plan(knowledgeBases=["Clients"]))
    tid = await _helper_thread(s)
    thread = await _row(mapp, AssistantThread, tid)
    job_id = await _job_on(mapp, thread, actor=s["hid"])
    data = {"base": "Clients", "title": "Acme", "text": "Acme buys fabric every March."}
    out = await et.knowledge_write(_ctx(mapp, thread, job_id), data)
    result = out.result["result"]
    assert result["status"] == "approval_required" and result["message"] == svc.MSG_WAITING_OWNER
    from zerolag.connections.models import Approval

    approval = await _row(mapp, Approval, result["approval_id"])
    assert approval.owner_id == s["oid"] and approval.status == "pending"


async def test_a_declined_helper_card_is_not_remembered(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    thread = await _row(mapp, AssistantThread, tid)
    job_id = await _job_on(mapp, thread, actor=s["hid"])
    async with mapp.state.sessionmaker() as db:
        approval = await svc.create(
            db,
            owner_id=s["oid"],
            agent_id=s["pid"],
            token_id=None,
            summary="Send mail",
            items=[svc.ItemIn("gmail", "SEND", "send", {"to": "a@b.co"})],
            settings=mapp.state.settings,
        )
        db.add(
            AssistantStep(
                job_id=job_id, seq=1, kind="tool", name="app_run", approval_id=approval.id
            )
        )
        await db.commit()
        memory_id = await store.propose_correction(
            db, mapp, owner_id=s["oid"], approval_id=approval.id, reason="Never email Acme."
        )
        await db.commit()
    assert memory_id is None
    assert await _memories(mapp, s["oid"]) == []


# --- the history index -----------------------------------------------------------------------


async def test_helper_threads_are_never_indexed_or_found(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    async with mapp.state.sessionmaker() as db:
        mid = await jobs.post_message(
            db, mapp.state.settings, tid, "text", {"text": TOPIC}, role="user"
        )
        await db.commit()
    await history.index_batch(mapp, limit=100)
    async with mapp.state.sessionmaker() as db:
        entries = (
            await db.scalars(select(HistoryEntry).where(HistoryEntry.owner_id == s["oid"]))
        ).all()
        assert tid not in {e.thread_id for e in entries}
        db.add(  # a stale entry for the helper thread
            HistoryEntry(
                owner_id=s["oid"],
                thread_id=tid,
                message_id=mid,
                at=datetime.now(UTC),
                embedding=await embed_text(mapp, TOPIC),
            )
        )
        await db.commit()
        found = await history.search(
            db,
            mapp,
            owner_id=s["oid"],
            exclude_thread_id=s["employee"].chat_thread_id,
            query=TOPIC,
            limit=8,
        )
    assert all("zeppelin" not in r["text"] for r in found)


# --- fix round 1: the owner's conversations stay the owner's ---------------------------------

OWNER_SECRET = "Owner's private ask about the Hamburg invoices"
HELPER_ASK = "Collaborator's test question"


async def _done_job(app, thread_id: str, request: str, answer: str = "Answered.") -> str:
    """A finished job on `thread_id` with `request` as its input and a result message."""
    thread = await _row(app, AssistantThread, thread_id)
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=thread.owner_id,
            agent_id=thread.agent_id,
            kind=employee_spec.KIND,
            status="done",
            model="m",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json=jobs.seal([{"role": "user", "content": request}], settings),
            actor_user_id=thread.helper_user_id,
            ended_at=datetime.now(UTC),
        )
        db.add(job)
        await db.flush()
        await jobs.post_message(
            db, settings, thread.id, "result", {"text": answer}, job_id=job.id, role="assistant"
        )
        await db.commit()
        return job.id


async def _rate(client, pid: str, job_id: str, rating: str = "up") -> httpx.Response:
    body = {"runId": job_id, "rating": rating, "from": "chat", "correction": "Be shorter."}
    return await client.post(f"/api/projects/{pid}/feedback", json=body)


async def test_owners_ratings_stay_out_of_the_collaborators_inbox(mapp):
    s = await _shared(mapp)
    owner_job = await _done_job(mapp, s["employee"].chat_thread_id, OWNER_SECRET)
    r = await _rate(s["owner"], s["pid"], owner_job)
    assert r.status_code == 201, r.text
    owner_item = r.json()["id"]
    # the collaborator can't rate the owner's answer either
    r = await _rate(s["helper"], s["pid"], owner_job)
    assert r.status_code == 404, r.text
    # their own test answer they can rate, and see
    tid = await _helper_thread(s)
    helper_job = await _done_job(mapp, tid, HELPER_ASK)
    r = await _rate(s["helper"], s["pid"], helper_job)
    assert r.status_code == 201, r.text
    helper_item = r.json()["id"]
    seen = await s["helper"].get(f"/api/projects/{s['pid']}/feedback")
    assert seen.status_code == 200, seen.text
    assert [i["id"] for i in seen.json()["items"]] == [helper_item]
    assert OWNER_SECRET not in seen.text and "Be shorter" in seen.text
    assert sum(seen.json()["counts"].values()) == 1
    # the owner sees both
    mine = (await s["owner"].get(f"/api/projects/{s['pid']}/feedback")).json()
    assert {i["id"] for i in mine["items"]} == {owner_item, helper_item}
    # acting on the owner's item is "not found"
    for action, body in (
        ("accept", {}),
        ("dismiss", {}),
        ("label", {"label": "fix"}),
        ("sort", {}),
    ):
        r = await s["helper"].post(
            f"/api/projects/{s['pid']}/feedback/{owner_item}/{action}", json=body
        )
        assert (r.status_code, r.json()) == (404, {"detail": "Not found"}), action


async def test_owners_saved_tests_are_hidden_from_the_collaborator(mapp):
    from zerolag.versions import cases as saved
    from zerolag.versions.models import CaseRun, SavedCase

    s = await _shared(mapp)
    settings = mapp.state.settings
    owner_case = {"input": OWNER_SECRET, "checks": [{"kind": "contains", "value": "x"}]}
    helper_case = {"input": HELPER_ASK, "checks": [{"kind": "contains", "value": "y"}]}
    async with mapp.state.sessionmaker() as db:
        rows = [
            SavedCase(
                project_id=s["pid"],
                owner_id=s["oid"],
                source=source,
                case_ciphertext=saved.seal_case(case, settings),
                case_hash=saved.case_hash(case),
            )
            for source, case in (("owner", owner_case), ("collaborator", helper_case))
        ]
        db.add_all(rows)
        await db.flush()
        owner_id, helper_id = rows[0].id, rows[1].id
        results = [
            {
                "caseId": owner_id,
                "index": 0,
                "input": OWNER_SECRET,
                "passed": False,
                "output": "secret output",
                "failures": ["missing x"],
                "tools_called": ["app_run"],
            },
            {
                "caseId": helper_id,
                "index": 1,
                "input": HELPER_ASK,
                "passed": True,
                "output": "fine",
                "failures": [],
                "tools_called": [],
            },
        ]
        run = CaseRun(
            project_id=s["pid"],
            owner_id=s["oid"],
            version_number=1,
            status="done",
            results_json=jobs.seal(results, settings),
            passed=1,
            total=2,
        )
        db.add(run)
        await db.commit()
        run_id = run.id
    listed = await s["helper"].get(f"/api/projects/{s['pid']}/cases")
    assert listed.status_code == 200, listed.text
    assert [c["id"] for c in listed.json()["cases"]] == [helper_id]
    assert listed.json()["hiddenCount"] == 1 and OWNER_SECRET not in listed.text
    own = (await s["owner"].get(f"/api/projects/{s['pid']}/cases")).json()
    assert len(own["cases"]) == 2 and "hiddenCount" not in own  # plan-1 shape
    edited = {"input": "Changed", "checks": [{"kind": "contains", "value": "x"}]}
    r = await s["helper"].put(f"/api/projects/{s['pid']}/cases/{owner_id}", json={"case": edited})
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})
    r = await s["helper"].delete(f"/api/projects/{s['pid']}/cases/{owner_id}")
    assert r.status_code == 404
    for path in (f"cases/runs/{run_id}", "cases/runs/latest"):
        r = await s["helper"].get(f"/api/projects/{s['pid']}/{path}")
        assert r.status_code == 200, r.text
        hidden, shown = r.json()["results"]
        assert hidden == {"caseId": owner_id, "index": 0, "passed": False, "hidden": True}
        assert shown["input"] == HELPER_ASK
        assert OWNER_SECRET not in r.text and "secret output" not in r.text
    # the owner still sees everything
    r = await s["owner"].get(f"/api/projects/{s['pid']}/cases/runs/{run_id}")
    assert r.json()["results"][0]["input"] == OWNER_SECRET


OWNER_CAP = "You've reached your daily spending limit of $10.00 for today."


async def test_collaborator_never_sees_the_owners_limit(mapp):
    from zerolag.proxy.limits import OWNER_LIMIT_MESSAGE

    s = await _shared(mapp)
    tid = await _helper_thread(s)
    thread = await _row(mapp, AssistantThread, tid)
    job_id = await _job_on(mapp, thread, status="error", actor=s["hid"])
    async with mapp.state.sessionmaker() as db:
        (await db.get(AssistantJob, job_id)).error = OWNER_CAP
        await jobs.post_message(
            db, mapp.state.settings, tid, "error", {"text": OWNER_CAP}, job_id=job_id
        )
        await db.commit()
    for path in (
        f"/api/assistant/threads/{tid}",
        f"/api/assistant/threads/{tid}/events",
        f"/api/employees/{s['pid']}/helper-thread",
    ):
        seen = await s["helper"].get(path)
        assert seen.status_code == 200, seen.text
        assert "$10.00" not in seen.text, path
        body = seen.json()
        assert body["job"]["error"] == OWNER_LIMIT_MESSAGE
        assert body["messages"][-1]["body"]["text"] == OWNER_LIMIT_MESSAGE
    # the owner sees their own sentence
    own = (await s["owner"].get(f"/api/assistant/threads/{tid}")).json()
    assert own["job"]["error"] == OWNER_CAP


async def test_removing_a_collaborator_stops_their_jobs_and_cards(mapp):
    from zerolag.connections.models import Approval

    s = await _shared(mapp)
    tid = await _helper_thread(s)
    thread = await _row(mapp, AssistantThread, tid)
    job_id = await _job_on(mapp, thread, status="waiting", actor=s["hid"])
    owner_job = await _job_on(mapp, await _row(mapp, AssistantThread, s["employee"].chat_thread_id))
    async with mapp.state.sessionmaker() as db:
        approval = await svc.create(
            db,
            owner_id=s["oid"],
            agent_id=s["pid"],
            token_id=None,
            summary="Send mail",
            items=[svc.ItemIn("gmail", "SEND", "send", {"to": "a@b.co"})],
            settings=mapp.state.settings,
        )
        db.add(
            AssistantStep(
                job_id=job_id, seq=1, kind="tool", name="app_run", approval_id=approval.id
            )
        )
        await db.commit()
        approval_id = approval.id
    # the collaborator leaving does the same as the owner removing them
    r = await s["helper"].delete(f"/api/projects/{s['pid']}/collaborators/{s['hid']}")
    assert r.status_code == 204, r.text
    assert (await _row(mapp, AssistantJob, job_id)).stop_requested is True
    assert (await _row(mapp, Approval, approval_id)).status == "expired"
    assert (await _row(mapp, AssistantJob, owner_job)).stop_requested is False  # the owner's
    assert (await s["owner"].get(f"/api/assistant/threads/{tid}")).status_code == 200


async def test_a_disabled_owner_closes_the_helper_thread(mapp):
    from zerolag.accounts.models import User

    s = await _shared(mapp)
    tid = await _helper_thread(s)
    async with mapp.state.sessionmaker() as db:
        (await db.get(User, s["oid"])).disabled_at = datetime.now(UTC)
        await db.commit()
    assert (await s["helper"].get(f"/api/assistant/threads/{tid}")).status_code == 404
    r = await s["helper"].get(f"/api/employees/{s['pid']}/helper-thread")
    assert r.status_code == 404


async def test_a_paused_employee_stops_collaborators_tests(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    r = await s["owner"].post(f"/api/employees/{s['employee'].id}/pause", json={})
    assert r.status_code == 200, r.text
    r = await s["helper"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "hi"})
    assert (r.status_code, r.json()) == (409, {"detail": "This AI employee is paused."})


async def _other_helper_thread(app, s: dict, email: str) -> AssistantThread:
    from zerolag.accounts.models import User

    async with app.state.sessionmaker() as db:
        user = User(email=email, password_hash="x")
        db.add(user)
        await db.flush()
        thread = AssistantThread(owner_id=s["oid"], agent_id=s["pid"], helper_user_id=user.id)
        db.add(thread)
        await db.commit()
        return thread


async def test_helper_jobs_have_their_own_slots(running):
    app = running
    Script(app, [FINAL])
    s = await _shared(app)
    tid = await _helper_thread(s)
    others = [await _other_helper_thread(app, s, f"h{i}@example.com") for i in range(3)]
    # three helpers' jobs running: beyond the helpers' 2 slots, and as many as the owner's 3
    for t in others:
        await _job_on(app, t, status="running", actor=t.helper_user_id)

    def start(thread_id: str):
        return jobs.start_job(
            app,
            owner_id=s["oid"],
            thread_id=thread_id,
            kind=employee_spec.KIND,
            messages=[{"role": "user", "content": "Hi"}],
            agent_id=s["pid"],
        )

    with pytest.raises(jobs.JobRefused, match="Collaborators already have 2 test conversations"):
        await start(tid)
    r = await s["helper"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "Hi"})
    assert (r.status_code, r.json()["detail"]) == (429, jobs.HELPER_BUSY)
    # the owner's own slots are untouched
    owner_job = await start(s["employee"].chat_thread_id)
    assert (await _ended(app, owner_job)).status == "done"
    # waiting: five helper jobs waiting fill the helpers' waiting slots
    async with app.state.sessionmaker() as db:
        for t in others:
            await db.execute(
                AssistantJob.__table__.update()
                .where(AssistantJob.thread_id == t.id)
                .values(status="waiting")
            )
        await db.commit()
    more = [await _other_helper_thread(app, s, f"w{i}@example.com") for i in range(2)]
    for t in more:
        await _job_on(app, t, status="waiting", actor=t.helper_user_id)
    with pytest.raises(jobs.JobRefused, match="Collaborators have 5 test conversations waiting"):
        await start(tid)


async def test_owners_views_leave_helper_jobs_out(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    await _job_on(mapp, await _row(mapp, AssistantThread, tid), actor=s["hid"])
    await _done_job(mapp, tid, HELPER_ASK)
    (row,) = (await s["owner"].get("/api/employees")).json()["employees"]
    assert row["busy"] is False and row["last_result_at"] is None
    assert (await s["owner"].get(f"/api/employees/{s['employee'].id}")).json()["busy"] is False


async def test_level8_evidence_leaves_helper_jobs_out(mapp):
    from test_level8_collect import NOW, _rows

    from zerolag.autonomy import collect

    s = await _shared(mapp)
    tid = await _helper_thread(s)
    await _done_job(mapp, tid, HELPER_ASK)
    owner_job = await _done_job(mapp, s["employee"].chat_thread_id, OWNER_SECRET)
    assert await collect.collect(mapp, s["pid"], NOW) == 1
    assert [r.run_id for r in await _rows(mapp, s["pid"])] == [owner_job]


# --- fix round 1: collaborators change an AI employee's plan within limits -------------------


async def _employee_tooled(kdb) -> None:
    from test_builder_employees import EMPLOYEE, employee_prd
    from test_sharing_routes_open import _tooled

    await _tooled(kdb, employee_prd())
    async with kdb() as db:
        db.add(Employee(project_id="a1", owner_id="u1", prd_version=1, status="active"))
        await db.commit()
    return EMPLOYEE


def _changed(**employee) -> dict:
    from test_builder_employees import EMPLOYEE, employee_prd

    return employee_prd(employee={**EMPLOYEE, **employee})


async def test_collaborator_changes_an_employees_instructions(kdb, app):
    from test_sharing_routes_open import _tool

    base = await _employee_tooled(kdb)
    role = {**base["role"], "instructions": "Every Monday, list my unread email by sender."}
    out = await _tool(kdb, "submit_prd", _changed(role=role), collaborator=True, app=app)
    assert not out.is_error, out.result


@pytest.mark.parametrize(
    "change",
    [
        {"routines": []},
        {"knowledgeBases": ["HR policies"]},
        {"apps": [{"app": "gmail", "actions": None}, {"app": "slack", "actions": None}]},
    ],
    ids=["drops-a-routine", "adds-a-knowledge-base", "adds-an-app"],
)
async def test_collaborator_cannot_touch_routines_apps_or_knowledge(kdb, app, change):
    from test_sharing_routes_open import _tool

    base = await _employee_tooled(kdb)
    out = await _tool(kdb, "submit_prd", _changed(**change), collaborator=True, app=app)
    assert out.is_error and out.result == (
        "Only the agent's owner can add knowledge, apps or routines."
    )
    edited = [{**base["routines"][0], "cron": "0 9 * * 1"}]
    out = await _tool(kdb, "submit_prd", _changed(routines=edited), collaborator=True, app=app)
    assert out.is_error
    # the owner may
    out = await _tool(kdb, "submit_prd", _changed(**change), collaborator=False, app=app)
    assert not out.is_error, out.result


async def test_collaborator_cannot_widen_an_apps_actions(kdb, app):
    from test_builder_employees import EMPLOYEE, employee_prd
    from test_sharing_routes_open import _tool, _tooled

    narrow = {**EMPLOYEE, "apps": [{"app": "gmail", "actions": ["GMAIL_FETCH_EMAILS"]}]}
    await _tooled(kdb, employee_prd(employee=narrow))
    async with kdb() as db:
        db.add(Employee(project_id="a1", owner_id="u1", prd_version=1, status="active"))
        await db.commit()
    out = await _tool(kdb, "submit_prd", _changed(), collaborator=True, app=app)
    assert out.is_error and out.result.startswith("Only the agent's owner can add")


async def _versions_made(app, pid: str) -> list[tuple[int, str]]:
    """The employee's versions as the Changes list credits them: (number, actor)."""
    from zerolag.versions.models import AgentChange

    async with app.state.sessionmaker() as db:
        rows = await db.execute(
            select(AgentChange.version_number, AgentChange.actor)
            .where(AgentChange.project_id == pid, AgentChange.kind == "version")
            .order_by(AgentChange.version_number)
        )
        return [(n, a) for n, a in rows.all()]


async def test_a_collaborators_employee_change_waits_for_the_owner(app):
    """A collaborator can plan a change to an AI employee but never put it live: approving
    refuses and changes nothing, the owner sees it waiting and approves it as theirs."""
    from test_builder_employees import employee_prd
    from test_generate_build import PRD
    from test_sharing_routes_open import _plan as store_plan

    from zerolag.autonomy.models import DeployEvent
    from zerolag.builder.models import PrdVersion, Project
    from zerolag.builder.prd import PrdView

    s = await _shared(app)
    plan = _plan()

    def version(employee: dict) -> dict:
        data = {**employee_prd(employee=employee), "modelTier": PRD["modelTier"], "version": 2}
        return PrdView.model_validate(data).model_dump(by_alias=True, mode="json")

    async def latest() -> PrdVersion:
        async with app.state.sessionmaker() as db:
            return await db.scalar(
                select(PrdVersion)
                .where(PrdVersion.project_id == s["pid"])
                .order_by(PrdVersion.version.desc())
                .limit(1)
            )

    async def needs_you() -> bool:
        rows = {p["id"]: p for p in (await s["owner"].get("/api/projects")).json()}
        return rows[s["pid"]]["needs_you"]

    # a change to its routines the collaborator couldn't have made: refused as before
    routines = {**plan, "role": {**plan["role"], "instructions": "Shorter."}, "routines": []}
    await store_plan(app, s["pid"], version(routines), s["oid"])
    r = await s["helper"].post(f"/api/projects/{s['pid']}/approve", json={})
    assert (r.status_code, r.json()) == (
        403,
        {"detail": "Only the agent's owner can add knowledge, apps or routines."},
    )

    shorter = {**plan, "role": {**plan["role"], "instructions": "Shorter summaries."}}
    await store_plan(app, s["pid"], version(shorter), s["oid"])
    waiting = await latest()
    assert not await needs_you()  # the owner's own draft doesn't ask the owner
    async with app.state.sessionmaker() as db:
        (await db.get(PrdVersion, waiting.id)).submitted_by = "collaborator"
        await db.commit()
    r = await s["helper"].post(f"/api/projects/{s['pid']}/approve", json={})
    assert (r.status_code, r.json()) == (
        409,
        {
            "detail": "Only the owner can put a change to an AI employee live. "
            "They'll see it waiting."
        },
    )
    employee = await _row(app, Employee, s["employee"].id)
    assert employee.prd_version == 1
    assert (await latest()).approved_at is None
    assert (await _row(app, Project, s["pid"])).status == "prd"
    assert await _versions_made(app, s["pid"]) == [(1, "owner")]
    # the owner sees it waiting: the Agents list and Home's team line
    assert await needs_you()
    assert (await s["owner"].get("/api/home")).json()["team"]["needs_you"] == 1
    # the owner approves it: live, credited to the owner
    r = await s["owner"].post(f"/api/projects/{s['pid']}/approve", json={})
    assert r.status_code == 200, r.text
    assert (await _row(app, Employee, s["employee"].id)).prd_version == waiting.version
    assert await _versions_made(app, s["pid"]) == [(1, "owner"), (2, "owner")]
    async with app.state.sessionmaker() as db:
        actors = (
            await db.scalars(
                select(DeployEvent.actor)
                .where(DeployEvent.project_id == s["pid"])
                .order_by(DeployEvent.version_number)
            )
        ).all()
    assert actors == ["owner", "owner"]
    assert not await needs_you()
    r = await s["helper"].post(f"/api/projects/{s['pid']}/approve", json={})
    assert (r.status_code, r.json()) == (409, {"detail": "This plan is already approved."})


async def test_submit_records_who_submitted_the_plan(kdb, app):
    from test_sharing_routes_open import dispatch

    from zerolag.builder.models import PrdVersion, Project

    base = await _employee_tooled(kdb)
    role = {**base["role"], "instructions": "Shorter summaries."}
    for collaborator, who in ((True, "collaborator"), (False, "owner")):
        async with kdb() as db:
            project = await db.get(Project, "a1")
            out = await dispatch(
                "submit_prd",
                _changed(role=role),
                db=db,
                project=project,
                app=app,
                collaborator=collaborator,
            )
            assert not out.is_error, out.result
            row = await db.scalar(
                select(PrdVersion)
                .where(PrdVersion.project_id == "a1")
                .order_by(PrdVersion.version.desc())
                .limit(1)
            )
            assert (row.version, row.submitted_by) == (2, who)
            await db.rollback()


async def test_collaborator_app_names_compare_like_the_previous_plans(kdb, app):
    """An app the plan already has, spelled with other case or spaces, adds nothing."""
    from test_sharing_routes_open import _tool

    from zerolag.builder.prd import Prd
    from zerolag.builder.tools import _adds_owner_things

    base = await _employee_tooled(kdb)
    previous = _changed()
    respelled = Prd.model_validate(_changed(apps=[{"app": " Gmail ", "actions": None}]))
    assert base["apps"][0]["app"] == "gmail"
    assert _adds_owner_things(previous, respelled) is False
    out = await _tool(
        kdb,
        "submit_prd",
        _changed(apps=[{"app": "GMAIL", "actions": None}]),
        collaborator=True,
        app=app,
    )
    assert not out.is_error, out.result


# --- fix round 2: the owner's Home and agents list ignore collaborators' tests ----------------


async def test_home_and_agents_list_ignore_collaborators_tests(mapp):
    s = await _shared(mapp)
    tid = await _helper_thread(s)
    await _done_job(mapp, tid, HELPER_ASK)
    failed = await _job_on(mapp, await _row(mapp, AssistantThread, tid), "error", s["hid"])
    async with mapp.state.sessionmaker() as db:
        (await db.get(AssistantJob, failed)).ended_at = datetime.now(UTC)
        await db.commit()
    rows = {p["id"]: p for p in (await s["owner"].get("/api/projects")).json()}
    row = rows[s["pid"]]
    assert row["needs_you"] is False and row["runs_week"] == 0
    home = (await s["owner"].get("/api/home")).json()
    assert [i for i in home["feed"] if i["kind"] in ("job_done", "job_error")] == []
    # the control: the owner's own failed job does need them, and shows on Home
    owner_thread = await _row(mapp, AssistantThread, s["employee"].chat_thread_id)
    mine = await _job_on(mapp, owner_thread, "error")
    async with mapp.state.sessionmaker() as db:
        (await db.get(AssistantJob, mine)).ended_at = datetime.now(UTC)
        await db.commit()
    rows = {p["id"]: p for p in (await s["owner"].get("/api/projects")).json()}
    assert rows[s["pid"]]["needs_you"] is True
    home = (await s["owner"].get("/api/home")).json()
    assert [i["kind"] for i in home["feed"] if i["kind"] in ("job_done", "job_error")] == [
        "job_error"
    ]


async def test_a_removed_collaborators_late_send_starts_nothing(running):
    """The route's check passed just before the removal committed: `start_job` checks again
    under the per-owner lock and refuses."""
    from zerolag.sharing.models import ProjectCollaborator

    app = running
    s = await _shared(app)
    tid = await _helper_thread(s)
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(ProjectCollaborator, (s["pid"], s["hid"])))
        await db.commit()
    with pytest.raises(jobs.JobRefused, match="That wasn't found."):
        await jobs.start_job(
            app,
            owner_id=s["oid"],
            thread_id=tid,
            kind=employee_spec.KIND,
            messages=[{"role": "user", "content": "Hi"}],
            agent_id=s["pid"],
        )
    async with app.state.sessionmaker() as db:
        assert (
            await db.scalars(select(AssistantJob).where(AssistantJob.thread_id == tid))
        ).all() == []


# --- final review: the owner's signals stay the owner's -------------------------------------


async def test_the_shared_list_shows_the_collaborator_only_their_own_tests(mapp):
    from zerolag.connections.models import Approval

    s = await _shared(mapp)
    tid = await _helper_thread(s)
    await _done_job(mapp, tid, HELPER_ASK)
    await _done_job(mapp, s["employee"].chat_thread_id, OWNER_SECRET)
    await _done_job(mapp, s["employee"].chat_thread_id, OWNER_SECRET)
    async with mapp.state.sessionmaker() as db:
        db.add(
            Approval(
                owner_id=s["oid"],
                agent_id=s["pid"],
                status="pending",
                dedupe_key="owner-card",
                expires_at=datetime.now(UTC).replace(year=2100),
            )
        )
        await db.commit()
    owners = {p["id"]: p for p in (await s["owner"].get("/api/projects")).json()}
    assert (owners[s["pid"]]["needs_you"], owners[s["pid"]]["runs_week"]) == (True, 2)
    (row,) = (await s["helper"].get("/api/projects/shared")).json()
    assert (row["needs_you"], row["runs_week"]) == (False, 1)


async def test_start_job_refuses_a_paused_employees_helper_thread(running):
    """The route checks the pause; `start_job` checks again for a send that raced it."""
    app = running
    s = await _shared(app)
    tid = await _helper_thread(s)
    async with app.state.sessionmaker() as db:
        (await db.get(Employee, s["employee"].id)).status = "paused"
        await db.commit()
    with pytest.raises(jobs.JobRefused, match="This AI employee is paused."):
        await jobs.start_job(
            app,
            owner_id=s["oid"],
            thread_id=tid,
            kind=employee_spec.KIND,
            messages=[{"role": "user", "content": "Hi"}],
            agent_id=s["pid"],
        )
