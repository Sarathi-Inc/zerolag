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
    assert result["status"] == "approval_required" and result["message"] == svc.MSG_WAITING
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
