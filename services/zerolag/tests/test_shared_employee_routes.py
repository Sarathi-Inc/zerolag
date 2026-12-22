"""Level 10 plan 2a, Task 3: the person's own chat, approvals, permissions and memory with a
shared AI employee.

Priya owns the AI employee and shares it with her organisation; Rahul (and Sam) are members.
Each person has their own chat thread with it; their approvals, standing permissions and
memories are theirs. Priya never reads Rahul's, and Rahul never reads Priya's. The owner-only
employee routes stay the owner's: a person with use access gets "not found".
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import FETCH, PLAN, SEND, Script, use
from test_builder_loop import PW
from test_employees import _plan

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.builder.models import PrdVersion, Project
from zerolag.config import Settings
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Approval, ApprovalItem, Connection, StandingPermission
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee, EmployeeRoutine
from zerolag.memory.models import Memory
from zerolag.orgs import service as orgs
from zerolag.orgs import shares

DBOS_DB = side_db("zerolag_dbos_test_shared_routes")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
NOT_FOUND = "That wasn't found."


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
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
        }
    )


@pytest_asyncio.fixture
async def running(app) -> AsyncIterator:
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


@pytest.fixture
def gmail(app) -> FakeProvider:
    f = FakeProvider()
    f.apps = [AppInfo("gmail", "Gmail")]
    f.actions["gmail"] = [
        ActionInfo(FETCH, "Fetch emails", {"type": "object"}),
        ActionInfo(SEND, "Send an email", {"type": "object"}),
    ]
    f.results[("gmail", FETCH)] = {"emails": [{"from": "a@b.test", "body": "Hello"}]}
    f.results[("gmail", SEND)] = {"sent": True}
    app.state.connection_providers = {"composio": f}
    return f


# --- people and the shared employee -----------------------------------------------------------


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _person(app, email: str) -> tuple[httpx.AsyncClient, str]:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, r.json()["id"]


async def _join(app, admin_id: str, user_id: str) -> None:
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, admin_id), await db.get(User, user_id)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()


async def _employee(app, owner: str) -> Employee:
    async with app.state.sessionmaker() as db:
        project = Project(owner_id=owner, title="Inbox helper", prompt="", status="ready")
        db.add(project)
        await db.flush()
        db.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner,
                version=1,
                data={"template": "employee", "employee": _plan()},
            )
        )
        await db.flush()
        employee = await activate(db, project, 1)
        await db.commit()
        return employee


async def _share(app, owner: str, project_id: str) -> str:
    async with app.state.sessionmaker() as db:
        owner_user = await db.get(User, owner)
        org_id = (await orgs.membership(db, owner)).org_id
        row = await shares.share(db, owner_user, "agent", project_id, "organisation", org_id)
        await db.commit()
        return row.id


async def _connect_gmail(app, owner_id: str) -> None:
    async with app.state.sessionmaker() as db:
        db.add(Connection(owner_id=owner_id, provider="composio", app="gmail", status="active"))
        await db.commit()


async def _ended(app, job_id: str, timeout: float = 15.0) -> AssistantJob:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        async with app.state.sessionmaker() as db:
            job = await db.get(AssistantJob, job_id)
        if job.status in ("done", "error", "stopped"):
            return job
        assert loop.time() < end, f"job is {job.status} ({job.error})"
        await asyncio.sleep(0.05)


async def _setup(app):
    """Priya owns the employee and shares it with her organisation; Rahul is a member."""
    priya_c, priya = await _person(app, "priya@x.io")
    rahul_c, rahul = await _person(app, "rahul@x.io")
    await _join(app, priya, rahul)
    employee = await _employee(app, priya)
    await _share(app, priya, employee.project_id)
    return (priya_c, priya), (rahul_c, rahul), employee


async def _say(c: httpx.AsyncClient, thread_id: str, message: str = "hi") -> str:
    r = await c.post(f"/api/assistant/threads/{thread_id}/messages", json={"message": message})
    assert r.status_code == 200, r.text
    return r.json()["job_id"]


# --- tests ------------------------------------------------------------------------------------


async def test_each_person_gets_own_chat_thread(running):
    app = running
    (priya_c, priya), (rahul_c, rahul), employee = await _setup(app)
    sam_c, sam = await _person(app, "sam@x.io")
    await _join(app, priya, sam)
    pid = employee.project_id
    try:
        view = (await rahul_c.get(f"/api/employees/{pid}")).json()
        assert (view["access"], view["owner_email"], view["agent_id"]) == (
            "use",
            "priya@x.io",
            pid,
        )
        assert view["chat_thread_id"] is None  # made on first open, never the owner's
        mine = (await priya_c.get(f"/api/employees/{employee.id}")).json()
        assert (mine["access"], mine["owner_email"]) == ("owner", "priya@x.io")
        assert mine["chat_thread_id"] == employee.chat_thread_id

        r = await rahul_c.get(f"/api/employees/{pid}/thread")
        assert r.status_code == 200, r.text
        rahul_thread = r.json()["id"]
        assert rahul_thread != employee.chat_thread_id
        assert (await rahul_c.get(f"/api/employees/{pid}/thread")).json()["id"] == rahul_thread
        assert (await rahul_c.get(f"/api/employees/{pid}")).json()["chat_thread_id"] == (
            rahul_thread
        )
        sam_thread = (await sam_c.get(f"/api/employees/{pid}/thread")).json()["id"]
        assert sam_thread not in (rahul_thread, employee.chat_thread_id)
        owner_thread = (await priya_c.get(f"/api/employees/{employee.id}/thread")).json()["id"]
        assert owner_thread == employee.chat_thread_id
        async with app.state.sessionmaker() as db:
            owners = dict(
                (
                    await db.execute(
                        select(AssistantThread.id, AssistantThread.owner_id).where(
                            AssistantThread.id.in_([rahul_thread, sam_thread, owner_thread])
                        )
                    )
                ).all()
            )
        assert owners == {rahul_thread: rahul, sam_thread: sam, owner_thread: priya}

        # Rahul chats on his own thread, as himself
        Script(app, [use("final_answer", {"text": "Hi Rahul."})])
        job = await _ended(app, await _say(rahul_c, rahul_thread))
        assert (job.status, job.owner_id, job.agent_id) == ("done", rahul, pid)

        # a new conversation replaces only his own thread
        r = await rahul_c.post(f"/api/employees/{pid}/thread/new", json={})
        assert r.status_code == 201, r.text
        fresh = r.json()["id"]
        assert fresh not in (rahul_thread, owner_thread, sam_thread)
        assert (await rahul_c.get(f"/api/employees/{pid}/thread")).json()["id"] == fresh
        async with app.state.sessionmaker() as db:
            old = await db.get(AssistantThread, rahul_thread)
            owner_row = await db.get(AssistantThread, owner_thread)
            sam_row = await db.get(AssistantThread, sam_thread)
            refreshed = await db.get(Employee, employee.id)
        assert old.archived_at is not None
        assert owner_row.archived_at is None and sam_row.archived_at is None
        assert refreshed.chat_thread_id == owner_thread  # the owner's thread stays on the row

        # the share is withdrawn: Rahul, who used it, is told so; Sam, who never did, finds
        # nothing; the owner is unchanged
        async with app.state.sessionmaker() as db:
            (row,) = await shares.shares_of(db, "agent", pid)
            await shares.withdraw(db, await db.get(User, priya), row.id)
            await db.commit()
        for path in (f"/api/employees/{pid}", f"/api/employees/{pid}/thread"):
            r = await rahul_c.get(path)
            assert (r.status_code, r.json()["detail"]) == (
                409,
                "This AI employee isn't shared with you any more.",
            )
            assert (await sam_c.get(path)).status_code == 404
        assert (await priya_c.get(f"/api/employees/{employee.id}/thread")).status_code == 200
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()


async def _routine_run(app, owner: str, employee: Employee) -> tuple[str, str]:
    """A finished run of one of the owner's routines: its thread and job."""
    async with app.state.sessionmaker() as db:
        routine = await db.scalar(
            select(EmployeeRoutine).where(EmployeeRoutine.employee_id == employee.id).limit(1)
        )
        thread = await db.scalar(
            select(AssistantThread).where(AssistantThread.routine_id == routine.id)
        )
        assert thread is not None and thread.owner_id == owner
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=owner,
            agent_id=employee.project_id,
            kind="employee",
            model="m",
            status="done",
            max_steps=10,
            max_usd=1,
            max_seconds=60,
            ended_at=datetime.now(UTC),
            input_json=jobs.seal([], app.state.settings),
        )
        db.add(job)
        await db.commit()
        return thread.id, job.id


async def test_person_cannot_read_owners_thread_or_runs(running):
    app = running
    (priya_c, priya), (rahul_c, _rahul), employee = await _setup(app)
    pid = employee.project_id
    routine_thread, routine_job = await _routine_run(app, priya, employee)
    try:
        owner_view = (await priya_c.get(f"/api/employees/{employee.id}")).json()
        assert [r["job_id"] for r in owner_view["runs"]] == [routine_job]
        assert owner_view["routines"]

        view = (await rahul_c.get(f"/api/employees/{pid}")).json()
        assert view["runs"] == []
        # The plan's routines in his own state: off, never run, no thread of the owner's.
        assert [r["key"] for r in view["routines"]] == [r["key"] for r in owner_view["routines"]]
        for r in view["routines"]:
            assert r["enabled"] is False and r["thread_id"] is None
            assert r["last_job_id"] is None and r["last_outcome"] is None
        assert view["chat_thread_id"] != employee.chat_thread_id
        for tid in (employee.chat_thread_id, routine_thread):
            assert (await rahul_c.get(f"/api/assistant/threads/{tid}")).status_code == 404
            assert (await rahul_c.get(f"/api/assistant/threads/{tid}/events")).status_code == 404
            r = await rahul_c.post(f"/api/assistant/threads/{tid}/messages", json={"message": "x"})
            assert r.status_code == 404
        assert (await rahul_c.get(f"/api/assistant/jobs/{routine_job}")).status_code == 404
        # by the employee's own id, as the owner reaches it: not his
        for path in (f"/api/employees/{employee.id}", f"/api/employees/{employee.id}/thread"):
            r = await rahul_c.get(path)
            assert (r.status_code, r.json()["detail"]) == (404, NOT_FOUND)
        r = await rahul_c.post(f"/api/employees/{employee.id}/thread/new", json={})
        assert r.status_code == 404
        # his thread route never hands out the owner's thread
        mine = (await rahul_c.get(f"/api/employees/{pid}/thread")).json()
        assert mine["id"] not in (employee.chat_thread_id, routine_thread)
        assert mine["messages"] == []
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_owner_cannot_read_persons_thread(running):
    app = running
    (priya_c, _priya), (rahul_c, rahul), employee = await _setup(app)
    pid = employee.project_id
    try:
        rahul_thread = (await rahul_c.get(f"/api/employees/{pid}/thread")).json()["id"]
        Script(app, [use("final_answer", {"text": "Private to Rahul."})])
        job = await _ended(app, await _say(rahul_c, rahul_thread, "my secret"))
        assert job.owner_id == rahul
        for path in (
            f"/api/assistant/threads/{rahul_thread}",
            f"/api/assistant/threads/{rahul_thread}/events",
            f"/api/assistant/jobs/{job.id}",
        ):
            assert (await priya_c.get(path)).status_code == 404, path
        r = await priya_c.post(
            f"/api/assistant/threads/{rahul_thread}/messages", json={"message": "x"}
        )
        assert r.status_code == 404
        owner_view = (await priya_c.get(f"/api/employees/{employee.id}")).json()
        assert owner_view["runs"] == [] and owner_view["busy"] is False
        owner_thread = (await priya_c.get(f"/api/employees/{employee.id}/thread")).json()
        assert owner_thread["id"] == employee.chat_thread_id
        assert owner_thread["messages"] == []
        # the owner's Delegate thread list never shows it either
        listed = (await priya_c.get("/api/assistant/threads")).json()
        ids = {t["id"] for t in (listed if isinstance(listed, list) else listed["threads"])}
        assert rahul_thread not in ids
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


def _send_then_answer(app) -> Script:
    send = {
        "app": "gmail",
        "action": SEND,
        "args": {"recipient_email": "a@acme.com", "body": "Hi"},
    }
    return Script(
        app,
        [PLAN],
        [use("app_run", send, 1)],
        [use("final_answer", {"text": "Sent."}, 2)],
    )


async def _waiting_approval(app, owner_id: str, timeout: float = 15.0) -> Approval:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        async with app.state.sessionmaker() as db:
            row = await db.scalar(
                select(Approval).where(Approval.owner_id == owner_id, Approval.status == "pending")
            )
        if row is not None:
            return row
        assert loop.time() < end, "no approval was asked for"
        await asyncio.sleep(0.05)


async def test_approvals_for_shared_employee_go_to_person(running, gmail):
    app = running
    (priya_c, priya), (rahul_c, rahul), employee = await _setup(app)
    pid = employee.project_id
    await _connect_gmail(app, priya)
    await _connect_gmail(app, rahul)
    try:
        rahul_thread = (await rahul_c.get(f"/api/employees/{pid}/thread")).json()["id"]
        _send_then_answer(app)
        job_id = await _say(rahul_c, rahul_thread, "Send Acme a hello")
        card = await _waiting_approval(app, rahul)
        assert (card.owner_id, card.agent_id) == (rahul, pid)

        listed = (await rahul_c.get("/api/approvals")).json()["approvals"]
        assert [(a["id"], a["agent_name"]) for a in listed] == [(card.id, "Inbox helper")]
        assert (await rahul_c.get("/api/approvals/count")).json() == {"pending": 1}
        detail = (await rahul_c.get(f"/api/approvals/{card.id}")).json()
        assert detail["agent_name"] == "Inbox helper"

        # Priya, the owner, sees none of it and can't answer it
        assert (await priya_c.get("/api/approvals")).json() == {"approvals": []}
        assert (await priya_c.get("/api/approvals/count")).json() == {"pending": 0}
        assert (await priya_c.get(f"/api/approvals/{card.id}")).status_code == 404
        r = await priya_c.post(f"/api/approvals/{card.id}/decision", json={"approve": True})
        assert r.status_code == 404

        r = await rahul_c.post(f"/api/approvals/{card.id}/decision", json={"approve": True})
        assert r.status_code == 200, r.text
        job = await _ended(app, job_id)
        assert (job.status, job.owner_id) == ("done", rahul)
        # the send went through Rahul's own Gmail, never Priya's
        assert [(c[0], c[2]) for c in gmail.calls] == [(rahul, SEND)]
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def _card(app, owner_id: str, agent_id: str) -> tuple[str, str]:
    from zerolag.connections import approvals as svc
    from zerolag.connections.approvals import ItemIn

    async with app.state.sessionmaker() as db:
        a = await svc.create(
            db,
            owner_id=owner_id,
            agent_id=agent_id,
            token_id=None,
            summary="Send mail",
            items=[ItemIn("gmail", SEND, "send", {"recipient_email": "a@acme.com"}, "Mail")],
            settings=app.state.settings,
        )
        await db.commit()
        item = await db.scalar(select(ApprovalItem.id).where(ApprovalItem.approval_id == a.id))
        return a.id, item


async def test_standing_permission_is_per_person(app, gmail):
    (priya_c, priya), (rahul_c, rahul), employee = await _setup(app)
    pid = employee.project_id
    stranger_c, _stranger = await _person(app, "stranger@y.io")
    await _connect_gmail(app, rahul)
    try:
        card, item = await _card(app, rahul, pid)
        r = await rahul_c.post(
            f"/api/approvals/{card}/decision",
            json={"approve": True, "always_allow": [{"item_id": item, "choice": "exact"}]},
        )
        assert r.status_code == 200, r.text
        async with app.state.sessionmaker() as db:
            rules = (
                await db.execute(select(StandingPermission.owner_id, StandingPermission.agent_id))
            ).all()
        assert rules == [(rahul, pid)]

        mine = (await rahul_c.get(f"/api/agents/{pid}/permissions")).json()["permissions"]
        assert [(p["app"], p["action"]) for p in mine] == [("gmail", SEND)]
        everything = (await rahul_c.get("/api/permissions")).json()["permissions"]
        assert [(p["agent_id"], p["agent_name"]) for p in everything] == [(pid, "Inbox helper")]

        # Priya's own list for her agent has none of Rahul's rules
        assert (await priya_c.get(f"/api/agents/{pid}/permissions")).json() == {"permissions": []}
        assert (await priya_c.get("/api/permissions")).json() == {"permissions": []}
        # her own rule stays hers
        async with app.state.sessionmaker() as db:
            own = StandingPermission(owner_id=priya, agent_id=pid, app="gmail", action=FETCH)
            db.add(own)
            await db.commit()
            own_id = own.id
        assert [
            p["action"]
            for p in (await rahul_c.get(f"/api/agents/{pid}/permissions")).json()["permissions"]
        ] == [SEND]
        r = await rahul_c.delete(f"/api/agents/{pid}/permissions/{own_id}")
        assert r.status_code == 404
        r = await rahul_c.delete(f"/api/agents/{pid}/permissions/gmail/{FETCH}")
        assert r.status_code == 404
        async with app.state.sessionmaker() as db:
            assert await db.get(StandingPermission, own_id) is not None

        # the auto limit is the agent's setting: read by the person, set only by the owner
        assert (await rahul_c.get(f"/api/agents/{pid}/auto-limit")).status_code == 200
        r = await rahul_c.put(f"/api/agents/{pid}/auto-limit", json={"limit": 5})
        assert r.status_code == 404
        assert (await priya_c.put(f"/api/agents/{pid}/auto-limit", json={"limit": 5})).json() == {
            "limit": 5
        }

        # someone without a share reaches none of it
        for path in (f"/api/agents/{pid}/permissions", f"/api/agents/{pid}/auto-limit"):
            assert (await stranger_c.get(path)).status_code == 404

        # Rahul revokes his own rule
        rule_id = mine[0]["id"]
        assert (await rahul_c.delete(f"/api/agents/{pid}/permissions/{rule_id}")).status_code == 204
        assert (await rahul_c.get(f"/api/agents/{pid}/permissions")).json() == {"permissions": []}
    finally:
        for c in (priya_c, rahul_c, stranger_c):
            await c.aclose()


def _remember(text_: str) -> dict:
    data = {
        "text": text_,
        "kind": "preference",
        "applies_to": "always",
        "basis": "stated",
        "sensitive": False,
    }
    return use("remember", data)


async def test_memory_written_in_persons_run_belongs_to_person(running):
    app = running
    (priya_c, _priya), (rahul_c, rahul), employee = await _setup(app)
    pid = employee.project_id
    fact = "Prefers summaries in bullet points."
    try:
        rahul_thread = (await rahul_c.get(f"/api/employees/{pid}/thread")).json()["id"]
        Script(app, [_remember(fact)], [use("final_answer", {"text": "Noted."}, 9)])
        job = await _ended(app, await _say(rahul_c, rahul_thread, "I like bullet points"))
        assert job.status == "done", job.error
        async with app.state.sessionmaker() as db:
            rows = (await db.scalars(select(Memory).where(Memory.text == fact))).all()
        assert [(m.owner_id, m.source_agent_id) for m in rows] == [(rahul, pid)]

        listed = (await rahul_c.get("/api/memory")).json()["memories"]
        (row,) = [m for m in listed if m["text"] == fact]
        assert (row["agent"], row["agent_id"], row["thread_id"]) == (
            "Inbox helper",
            pid,
            rahul_thread,
        )
        assert all(m["text"] != fact for m in (await priya_c.get("/api/memory")).json()["memories"])
        r = await priya_c.delete(f"/api/memory/{row['id']}")
        assert r.status_code == 404
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_owner_only_routes_404_for_user(app):
    (priya_c, _priya), (rahul_c, _rahul), employee = await _setup(app)
    pid = employee.project_id
    async with app.state.sessionmaker() as db:
        routine_id = await db.scalar(
            select(EmployeeRoutine.id).where(EmployeeRoutine.employee_id == employee.id).limit(1)
        )
    try:
        for key in (employee.id, pid):
            for method, path in (
                ("POST", f"/api/employees/{key}/pause"),
                ("POST", f"/api/employees/{key}/resume"),
                ("GET", f"/api/employees/{key}/helper-threads"),
                ("GET", f"/api/employees/{key}/helper-thread"),
                ("POST", f"/api/employees/{key}/helper-thread/new"),
                ("GET", f"/api/employees/{key}/outside"),
                ("POST", f"/api/employees/{key}/outside/enable"),
                ("POST", f"/api/employees/{key}/outside/keys"),
            ):
                r = await rahul_c.request(method, path, json={"name": "k"})
                assert r.status_code == 404, (method, path, r.status_code, r.text)
        for method, path, body in (
            ("POST", f"/api/employees/routines/{routine_id}/run", {}),
            ("POST", f"/api/employees/routines/{routine_id}/enabled", {"enabled": False}),
        ):
            r = await rahul_c.request(method, path, json=body)
            assert r.status_code == 404, (method, path, r.text)
        # the list stays the owner's (shared ones come from the sharing list)
        assert (await rahul_c.get("/api/employees")).json() == {"employees": []}
        owner_list = (await priya_c.get("/api/employees")).json()["employees"]
        assert [e["id"] for e in owner_list] == [employee.id]
        async with app.state.sessionmaker() as db:
            row = await db.get(Employee, employee.id)
            assert row.status == "active"
        # the owner's own routes still work for her
        assert (
            await priya_c.post(f"/api/employees/{employee.id}/pause", json={})
        ).status_code == 200
        assert (await priya_c.get(f"/api/employees/{pid}/helper-threads")).status_code == 200
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_use_share_is_not_a_collaborator_on_agent_routes(app, kdb):
    """A use share lets a person use an AI employee as themselves; it never makes them a
    collaborator acting as the owner. Every agent route (`agent_access`) is "not found" for
    them, while a real collaborator keeps what they had."""
    from zerolag.sharing.models import ProjectCollaborator

    (priya_c, priya), (rahul_c, _rahul), _employee_row = await _setup(app)
    carol_c, carol = await _person(app, "carol@elsewhere.io")  # a collaborator, any org
    async with app.state.sessionmaker() as db:
        project = Project(owner_id=priya, title="Mailer", prompt="p", status="ready")
        db.add(project)
        await db.flush()
        db.add(ProjectCollaborator(project_id=project.id, user_id=carol, added_by=priya))
        await db.commit()
        pid = project.id
    await _share(app, priya, pid)
    gets = (
        f"/api/projects/{pid}",
        f"/api/projects/{pid}/versions",
        f"/api/projects/{pid}/feedback",
        f"/api/projects/{pid}/changes",
        f"/api/projects/{pid}/cases",
        f"/api/projects/{pid}/preview",
        f"/api/knowledge/agents/{pid}",
    )
    try:
        for path in gets:
            r = await rahul_c.get(path)
            assert r.status_code == 404, (path, r.status_code, r.text)
            # the collaborator reaches each route just as the owner does (a plain project
            # without a template answers some with 409, for both)
            r, owner_r = await carol_c.get(path), await priya_c.get(path)
            assert r.status_code == owner_r.status_code != 404, (path, r.status_code, r.text)
        # builder turns: refused before the body is read for the person; the collaborator
        # reaches the route (an empty body is only invalid)
        r = await rahul_c.post(f"/api/projects/{pid}/messages", json={})
        assert r.status_code == 404, r.text
        r = await carol_c.post(f"/api/projects/{pid}/messages", json={})
        assert r.status_code == 422, r.text
        # owner-only sharing: the collaborator is told it is the owner's; the person finds nothing
        assert (await rahul_c.get(f"/api/projects/{pid}/sharing")).status_code == 404
        assert (await carol_c.get(f"/api/projects/{pid}/sharing")).status_code == 403
        assert (await priya_c.get(f"/api/projects/{pid}/sharing")).status_code == 200
        r = await rahul_c.post(f"/api/projects/{pid}/invite-links", json={})
        assert r.status_code == 404
    finally:
        for c in (priya_c, rahul_c, carol_c):
            await c.aclose()


async def _used(app, person: str, employee: Employee) -> str:
    """The person's own chat thread with a finished job on it: they used the employee."""
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(owner_id=person, agent_id=employee.project_id, title="Chat")
        db.add(thread)
        await db.flush()
        db.add(
            AssistantJob(
                thread_id=thread.id,
                owner_id=person,
                agent_id=employee.project_id,
                kind="employee",
                model="m",
                status="done",
                max_steps=10,
                max_usd=1,
                max_seconds=60,
                ended_at=datetime.now(UTC),
                input_json=jobs.seal([], app.state.settings),
            )
        )
        await db.commit()
        return thread.id


async def test_former_member_finds_nothing_current_member_is_told(kdb, running):
    """Someone removed from (or who left) the organisation finds nothing, even after using
    the employee; a member whose share was withdrawn is told it isn't shared any more."""
    from zerolag.employees import spec as employee_spec

    app = running
    (priya_c, priya), (rahul_c, rahul), employee = await _setup(app)
    sam_c, sam = await _person(app, "sam@x.io")
    tom_c, tom = await _person(app, "tom@x.io")
    await _join(app, priya, sam)
    await _join(app, priya, tom)
    pid = employee.project_id
    threads = {p: await _used(app, p, employee) for p in (rahul, sam, tom)}
    async with app.state.sessionmaker() as db:
        await orgs.remove_member(db, await db.get(User, priya), rahul)  # removed by an admin
        await orgs.leave(db, await db.get(User, sam))  # left
        await db.commit()

    async def start(person: str) -> None:
        await jobs.start_job(
            app,
            owner_id=person,
            thread_id=threads[person],
            kind=employee_spec.KIND,
            messages=[{"role": "user", "content": "hi"}],
            agent_id=pid,
        )

    try:
        for c, person in ((rahul_c, rahul), (sam_c, sam)):
            for method, path in (
                ("GET", f"/api/employees/{pid}"),
                ("GET", f"/api/employees/{pid}/thread"),
                ("POST", f"/api/employees/{pid}/thread/new"),
            ):
                r = await c.request(method, path, json={})
                assert (r.status_code, r.json()["detail"]) == (404, NOT_FOUND), (person, path)
            r = await c.post(
                f"/api/assistant/threads/{threads[person]}/messages", json={"message": "hi"}
            )
            assert r.status_code == 404, r.text
            with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
                await start(person)
        # Tom is still a member: the share is withdrawn, and he is told so
        assert (await tom_c.get(f"/api/employees/{pid}")).status_code == 200
        async with app.state.sessionmaker() as db:
            (row,) = await shares.shares_of(db, "agent", pid)
            await shares.withdraw(db, await db.get(User, priya), row.id)
            await db.commit()
        for method, path in (
            ("GET", f"/api/employees/{pid}"),
            ("GET", f"/api/employees/{pid}/thread"),
            ("POST", f"/api/employees/{pid}/thread/new"),
        ):
            r = await tom_c.request(method, path, json={})
            assert (r.status_code, r.json()["detail"]) == (
                409,
                "This AI employee isn't shared with you any more.",
            ), path
        with pytest.raises(jobs.JobRefused, match="isn't shared with you any more"):
            await start(tom)
    finally:
        for c in (priya_c, rahul_c, sam_c, tom_c):
            await c.aclose()


async def test_own_rules_stay_listable_and_revocable_after_share_ends(app, gmail):
    """A person's own "always allow" rules on an AI employee no longer shared with them can
    still be listed and revoked; nothing of the owner's shows."""
    (priya_c, priya), (rahul_c, rahul), employee = await _setup(app)
    pid = employee.project_id
    stranger_c, _ = await _person(app, "stranger@y.io")
    async with app.state.sessionmaker() as db:
        mine = StandingPermission(owner_id=rahul, agent_id=pid, app="gmail", action=SEND)
        hers = StandingPermission(owner_id=priya, agent_id=pid, app="gmail", action=FETCH)
        db.add_all([mine, hers])
        await db.commit()
        mine_id, hers_id = mine.id, hers.id
        (row,) = await shares.shares_of(db, "agent", pid)
        await shares.withdraw(db, await db.get(User, priya), row.id)
        await db.commit()
    try:
        listed = (await rahul_c.get(f"/api/agents/{pid}/permissions")).json()["permissions"]
        assert [(p["id"], p["action"]) for p in listed] == [(mine_id, SEND)]
        r = await rahul_c.delete(f"/api/agents/{pid}/permissions/{hers_id}")
        assert r.status_code == 404
        r = await rahul_c.delete(f"/api/agents/{pid}/permissions/gmail/{FETCH}")
        assert r.status_code == 404
        assert (await rahul_c.delete(f"/api/agents/{pid}/permissions/{mine_id}")).status_code == 204
        assert (await rahul_c.get(f"/api/agents/{pid}/permissions")).status_code == 404
        # by app and action too
        async with app.state.sessionmaker() as db:
            db.add(StandingPermission(owner_id=rahul, agent_id=pid, app="gmail", action=SEND))
            await db.commit()
        r = await rahul_c.delete(f"/api/agents/{pid}/permissions/gmail/{SEND}")
        assert r.status_code == 204
        async with app.state.sessionmaker() as db:
            left = (await db.execute(select(StandingPermission.owner_id))).scalars().all()
        assert left == [priya]
        # without rules of their own and without access: still not found
        assert (await stranger_c.get(f"/api/agents/{pid}/permissions")).status_code == 404
    finally:
        for c in (priya_c, rahul_c, stranger_c):
            await c.aclose()
