"""Level 10 plan 2a, Task 2: a shared AI employee runs as the person using it.

Rahul uses Priya's AI employee through a use share. His job runs as him (his apps, his cost,
his model token); the plan, app permissions and the agent's own knowledge are Priya's agent's.
Priya's connections and knowledge base are never written or served for his run.
"""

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
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import FETCH, PLAN, SEND, Script, _last_results, use
from test_employees import _plan

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.builder.models import PrdVersion, Project
from zerolag.config import Settings
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import AppCall, Connection
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.connections.service import NOT_CONNECTED
from zerolag.employees import spec as employee_spec
from zerolag.employees import tools as employee_tools
from zerolag.employees import who
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee
from zerolag.knowledge import tool as knowledge_tool
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.proxy.tokens import ModelToken
from zerolag.tools.models import ToolEvent

DBOS_DB = side_db("zerolag_dbos_test_shared_runs")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
NOT_ALLOWED = "This agent isn't allowed to use that app."
PW = "correct horse battery"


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
    app.state.connection_providers = {"composio": f}
    return f


# --- people and the shared employee -----------------------------------------------------------


async def _person(app, email: str) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email=email, password_hash="x")
        db.add(user)
        await db.flush()
        await orgs.create_personal_org(db, user)
        await db.commit()
        return user.id


async def _join(app, admin_id: str, user_id: str) -> None:
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, admin_id), await db.get(User, user_id)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()


async def _employee(app, owner: str, plan: dict | None = None) -> Employee:
    async with app.state.sessionmaker() as db:
        project = Project(owner_id=owner, title="Inbox helper", prompt="", status="ready")
        db.add(project)
        await db.flush()
        db.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner,
                version=1,
                data={"template": "employee", "employee": plan or _plan()},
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


async def _withdraw(app, owner: str, share_id: str) -> None:
    async with app.state.sessionmaker() as db:
        await shares.withdraw(db, await db.get(User, owner), share_id)
        await db.commit()


async def _thread(app, person: str, employee: Employee) -> str:
    """The person's own chat thread with the shared employee. Until Task 3 makes the employee
    chat index per (agent, person), the owner's chat thread is archived to make room."""
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantThread)
            .where(AssistantThread.id == employee.chat_thread_id)
            .values(archived_at=datetime.now(UTC))
        )
        thread = AssistantThread(owner_id=person, agent_id=employee.project_id, title="Chat")
        db.add(thread)
        await db.commit()
        return thread.id


async def _connect_gmail(app, owner_id: str) -> None:
    async with app.state.sessionmaker() as db:
        db.add(Connection(owner_id=owner_id, provider="composio", app="gmail", status="active"))
        await db.commit()


async def _start(app, person: str, thread_id: str, employee: Employee) -> str:
    return await jobs.start_job(
        app,
        owner_id=person,
        thread_id=thread_id,
        kind=employee_spec.KIND,
        messages=[{"role": "user", "content": "What came in today?"}],
        agent_id=employee.project_id,
    )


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
    priya = await _person(app, "priya@x.io")
    rahul = await _person(app, "rahul@x.io")
    await _join(app, priya, rahul)
    employee = await _employee(app, priya)
    share_id = await _share(app, priya, employee.project_id)
    return priya, rahul, employee, share_id


def _fetch_then_answer(app) -> Script:
    return Script(
        app,
        [PLAN],
        [use("app_run", {"app": "gmail", "action": FETCH, "args": {}}, 1)],
        [use("final_answer", {"text": "Done."}, 2)],
    )


# --- tests ------------------------------------------------------------------------------------


async def test_person_runs_shared_employee_as_themselves(running, gmail):
    app = running
    priya, rahul, employee, _ = await _setup(app)
    thread_id = await _thread(app, rahul, employee)
    Script(app, [use("final_answer", {"text": "Hi Rahul."})])
    job = await _ended(app, await _start(app, rahul, thread_id, employee))
    assert (job.status, job.owner_id, job.agent_id) == ("done", rahul, employee.project_id)
    async with app.state.sessionmaker() as db:
        token = await db.get(ModelToken, job.token_id)
        found, level = await who.employee_for(db, rahul, employee.project_id)
        assert await who.agent_owner_id(db, employee.project_id) == priya
    assert (token.owner_id, token.agent_id, token.purpose) == (
        rahul,
        employee.project_id,
        "employee",
    )
    assert (found.id, level) == (employee.id, "use")
    # the owner is unchanged: her own employee, as the owner
    async with app.state.sessionmaker() as db:
        assert (await who.employee_for(db, priya, employee.project_id))[1] == "owner"
    # outside tasks stay the owner's: a person's outside thread starts nothing
    async with app.state.sessionmaker() as db:
        outside = AssistantThread(owner_id=rahul, agent_id=employee.project_id, outside=True)
        db.add(outside)
        await db.commit()
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await jobs.start_job(
            app,
            owner_id=rahul,
            thread_id=outside.id,
            kind=employee_spec.KIND,
            messages=[{"role": "user", "content": "hi"}],
            agent_id=employee.project_id,
            outside=True,
        )


async def test_run_uses_persons_connection_not_owners(running, gmail):
    app = running
    priya, rahul, employee, _ = await _setup(app)
    await _connect_gmail(app, priya)  # only Priya has Gmail
    thread_id = await _thread(app, rahul, employee)
    model = _fetch_then_answer(app)
    job = await _ended(app, await _start(app, rahul, thread_id, employee))
    assert job.status == "done"
    (refused,) = _last_results(model.seen[2])
    assert NOT_CONNECTED in refused
    assert gmail.calls == []  # never served from Priya's connection


async def test_agent_app_permissions_come_from_agent(running, gmail):
    app = running
    priya, rahul, employee, _ = await _setup(app)
    await _connect_gmail(app, rahul)
    thread_id = await _thread(app, rahul, employee)
    _fetch_then_answer(app)
    job = await _ended(app, await _start(app, rahul, thread_id, employee))
    assert job.status == "done"
    # the agent's plan allows Gmail reads: served from Rahul's own connection
    assert [(c[0], c[2]) for c in gmail.calls] == [(rahul, FETCH)]
    # a plan without Gmail (Priya's change) refuses Rahul's next run, though he has Gmail
    no_gmail = await _employee(app, priya, _plan(apps=[]))
    await _share(app, priya, no_gmail.project_id)
    other_thread = await _thread(app, rahul, no_gmail)
    model = _fetch_then_answer(app)
    job = await _ended(app, await _start(app, rahul, other_thread, no_gmail))
    (refused,) = _last_results(model.seen[2])
    assert NOT_ALLOWED in refused
    assert len(gmail.calls) == 1


async def test_agent_knowledge_readable_not_writable_for_user(app, kdb, monkeypatch):
    from test_knowledge_scope import _doc

    from zerolag_knowledge.models import KnowledgeBase

    priya = await _person(app, "priya@x.io")
    rahul = await _person(app, "rahul@x.io")
    stranger = await _person(app, "stranger@x.io")
    await _join(app, priya, rahul)
    employee = await _employee(app, priya, _plan(knowledgeBases=["Policies"]))
    async with kdb() as db:
        db.add(
            KnowledgeBase(
                id="kb_own",
                account_id=priya,
                name="Inbox helper",
                level="agent",
                agent_id=employee.project_id,
            )
        )
        await db.flush()
        db.add(_doc("d_own", "kb_own"))
        await db.commit()
    seen = []

    async def fake_retrieve(db, app, scope, query, owner_id, k):
        seen.append((owner_id, scope.document_ids))
        return [], None

    monkeypatch.setattr(knowledge_tool, "retrieve_passages", fake_retrieve)

    class Req:
        pass

    req = Req()
    req.app = app

    async def search_as(person: str) -> None:
        token = ModelToken(owner_id=person, agent_id=employee.project_id, purpose="employee")
        out = await knowledge_tool.runner(req, token)({"query": "q", "k": 3}, None)
        assert out.ok

    await search_as(rahul)  # not shared yet: nothing
    await _share(app, priya, employee.project_id)
    await search_as(rahul)
    await search_as(stranger)
    await search_as(priya)
    # Rahul searches the agent's own documents (charged to him); a stranger reaches none
    assert seen == [
        (rahul, set()),
        (rahul, {"d_own"}),
        (stranger, set()),
        (priya, {"d_own"}),
    ]
    async with app.state.sessionmaker() as db:
        assert await knowledge_tool.project_id_for(db, rahul, employee.project_id) == (
            employee.project_id
        )
        assert await knowledge_tool.project_id_for(db, stranger, employee.project_id) is None
    # writes: only the owner's runs write to the plan's bases; Rahul's never do
    assert await employee_tools._writable_bases(app, priya, employee.project_id) == {"policies"}
    assert await employee_tools._writable_bases(app, rahul, employee.project_id) == set()
    refused = await employee_tools.write_document(
        app,
        owner_id=rahul,
        agent_id=employee.project_id,
        base="Policies",
        title="Note",
        text="Hello",
    )
    assert refused is not None
    async with kdb() as db:
        assert (
            await db.scalar(select(KnowledgeBase.id).where(KnowledgeBase.account_id == rahul))
            is None
        )


async def test_withdrawn_share_refuses_new_job_409(running, gmail):
    app = running
    priya, rahul, employee, share_id = await _setup(app)
    thread_id = await _thread(app, rahul, employee)
    Script(app, [use("final_answer", {"text": "Hi."})])
    assert (await _ended(app, await _start(app, rahul, thread_id, employee))).status == "done"
    await _withdraw(app, priya, share_id)
    with pytest.raises(jobs.JobRefused, match="This AI employee isn't shared with you any more."):
        await _start(app, rahul, thread_id, employee)
    async with app.state.sessionmaker() as db:
        with pytest.raises(who.SharedAway):
            await who.employee_for(db, rahul, employee.project_id)
    # the same through the chat route: 409 with the sentence
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/api/auth/signup", json={"email": "sam@x.io", "password": PW})
        assert r.status_code == 201
        async with app.state.sessionmaker() as db:
            sam = await db.scalar(select(User.id).where(User.email == "sam@x.io"))
        await _join(app, priya, sam)
        share_id = await _share(app, priya, employee.project_id)
        async with app.state.sessionmaker() as db:
            # Rahul's thread makes way (one plain chat per employee until Task 3)
            await db.execute(
                update(AssistantThread)
                .where(AssistantThread.id == thread_id)
                .values(archived_at=datetime.now(UTC))
            )
            thread = AssistantThread(owner_id=sam, agent_id=employee.project_id, title="Chat")
            db.add(thread)
            await db.commit()
        Script(app, [use("final_answer", {"text": "Hi Sam."})])
        r = await c.post(f"/api/assistant/threads/{thread.id}/messages", json={"message": "hi"})
        assert r.status_code == 200
        assert (await _ended(app, r.json()["job_id"])).owner_id == sam
        await _withdraw(app, priya, share_id)
        r = await c.post(f"/api/assistant/threads/{thread.id}/messages", json={"message": "hi"})
        assert (r.status_code, r.json()["detail"]) == (409, who.SHARED_AWAY)


async def test_running_job_finishes_after_withdraw(running, gmail):
    app = running
    priya, rahul, employee, share_id = await _setup(app)
    thread_id = await _thread(app, rahul, employee)
    first_turn, go_on = asyncio.Event(), asyncio.Event()

    def caller(app_, plaintext):
        async def call(model, system, messages, tools, max_tokens):
            turn = sum(1 for m in messages if m["role"] == "assistant")
            if turn == 0:
                return jobs.ModelReply([PLAN], Decimal(0))
            first_turn.set()
            await go_on.wait()
            return jobs.ModelReply([use("final_answer", {"text": "Done."}, 2)], Decimal(0))

        return call

    app.state.assistant_model_caller = caller
    job_id = await _start(app, rahul, thread_id, employee)
    await asyncio.wait_for(first_turn.wait(), 10)
    await _withdraw(app, priya, share_id)  # while the job is running
    go_on.set()
    job = await _ended(app, job_id)
    assert (job.status, job.owner_id) == ("done", rahul)
    with pytest.raises(jobs.JobRefused, match="isn't shared with you any more"):
        await _start(app, rahul, thread_id, employee)


async def test_no_share_is_no_employee(running, gmail):
    app = running
    priya = await _person(app, "priya@x.io")
    colleague = await _person(app, "colleague@x.io")
    stranger = await _person(app, "stranger@x.io")
    await _join(app, priya, colleague)
    employee = await _employee(app, priya)
    # a colleague, before anything is shared
    thread_id = await _thread(app, colleague, employee)
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await _start(app, colleague, thread_id, employee)
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantThread)
            .where(AssistantThread.id == thread_id)
            .values(archived_at=datetime.now(UTC))
        )
        await db.commit()
    # a share to the organisation doesn't reach someone outside it
    await _share(app, priya, employee.project_id)
    thread_id = await _thread(app, stranger, employee)
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await _start(app, stranger, thread_id, employee)
    async with app.state.sessionmaker() as db:
        with pytest.raises(LookupError) as e:
            await who.employee_for(db, stranger, "prj_nope")
        assert not isinstance(e.value, who.SharedAway)
    # nor someone removed from the organisation, at once
    async with app.state.sessionmaker() as db:
        await orgs.remove_member(db, await db.get(User, priya), colleague)
        await db.commit()
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantThread)
            .where(AssistantThread.id == thread_id)
            .values(archived_at=datetime.now(UTC))
        )
        await db.commit()
    thread_id = await _thread(app, colleague, employee)
    with pytest.raises(jobs.JobRefused):
        await _start(app, colleague, thread_id, employee)


async def test_usage_rows_charged_to_person(running, gmail):
    app = running
    priya, rahul, employee, _ = await _setup(app)
    await _connect_gmail(app, priya)
    await _connect_gmail(app, rahul)
    thread_id = await _thread(app, rahul, employee)
    _fetch_then_answer(app)
    job = await _ended(app, await _start(app, rahul, thread_id, employee))
    assert job.status == "done"
    async with app.state.sessionmaker() as db:
        calls = (await db.execute(select(AppCall.owner_id, AppCall.agent_id))).all()
        events = set((await db.scalars(select(ToolEvent.owner_id))).all())
        tokens = set(
            await db.scalars(select(ModelToken.owner_id).where(ModelToken.purpose == "employee"))
        )
    assert calls == [(rahul, employee.project_id)]
    assert events == {rahul}
    assert tokens == {rahul}
