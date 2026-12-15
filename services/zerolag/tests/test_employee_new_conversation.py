"""Level 6 plan 2, Task 5: `POST /api/employees/{id}/thread/new` starts a fresh chat thread."""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import Script, use
from test_employees import _employee

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantThread
from zerolag.config import Settings
from zerolag.employees import spec as employee_spec
from zerolag.employees.models import Employee
from zerolag.memory.models import Memory

DBOS_DB = side_db("zerolag_dbos_test_new_conversation")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
PW = "correct-horse-battery"
BUSY = "Wait for the current job to finish, or stop it, before starting a new conversation."
FACT = "Prefers short summaries with the key number first."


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


async def _client(app, email: str = "owner@example.com") -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, (await c.get("/api/auth/me")).json()["id"]


async def _thread(app, thread_id) -> AssistantThread:
    async with app.state.sessionmaker() as db:
        return await db.get(AssistantThread, thread_id)


async def _job_row(app, employee: Employee, status: str) -> None:
    async with app.state.sessionmaker() as db:
        db.add(
            AssistantJob(
                thread_id=employee.chat_thread_id,
                owner_id=employee.owner_id,
                agent_id=employee.project_id,
                kind=employee_spec.KIND,
                status=status,
                model="m",
                max_steps=10,
                max_usd=Decimal(1),
                max_seconds=60,
                input_json="x",
            )
        )
        await db.commit()


async def test_new_conversation_clears_outside_data(running):
    """A new employee conversation saves the person's own words as active again."""
    app = running
    c, owner = await _client(app)
    try:
        employee = await _employee(app, owner)
        old = employee.chat_thread_id
        async with app.state.sessionmaker() as db:
            (await db.get(AssistantThread, old)).read_outside_data = True
            await db.commit()
        r = await c.post(f"/api/employees/{employee.id}/thread/new", json={})
        assert r.status_code == 201
        new = r.json()["id"]
        assert new != old
        assert (await _thread(app, new)).read_outside_data is False
        remember = use(
            "remember",
            {
                "text": FACT,
                "kind": "preference",
                "applies_to": "always",
                "basis": "stated",
                "sensitive": False,
            },
            0,
        )
        Script(app, [remember], [use("final_answer", {"text": "Done."}, 9)])
        job_id = await jobs.start_job(
            app,
            owner_id=owner,
            thread_id=new,
            kind=employee_spec.KIND,
            messages=[{"role": "user", "content": "Please help."}],
            agent_id=employee.project_id,
        )
        for _ in range(300):
            async with app.state.sessionmaker() as db:
                job = await db.get(AssistantJob, job_id)
            if job.status in ("done", "error", "stopped"):
                break
            await asyncio.sleep(0.05)
        assert job.status == "done"
        async with app.state.sessionmaker() as db:
            (row,) = (await db.scalars(select(Memory).where(Memory.owner_id == owner))).all()
        assert (row.status, row.text) == ("active", FACT)
    finally:
        await c.aclose()


@pytest.mark.parametrize("status", ["running", "waiting"])
async def test_new_conversation_refused_while_job_runs(mapp, status):
    c, owner = await _client(mapp)
    try:
        employee = await _employee(mapp, owner)
        old = employee.chat_thread_id
        await _job_row(mapp, employee, status)
        r = await c.post(f"/api/employees/{employee.id}/thread/new", json={})
        assert r.status_code == 409 and r.json()["detail"] == BUSY
        assert (await _thread(mapp, old)).archived_at is None
        async with mapp.state.sessionmaker() as db:
            assert (
                await db.get(Employee, employee.id, populate_existing=True)
            ).chat_thread_id == old
    finally:
        await c.aclose()


async def test_new_conversation_other_owner_404(mapp):
    a, owner = await _client(mapp)
    b, _ = await _client(mapp, "other@example.com")
    try:
        employee = await _employee(mapp, owner)
        r = await b.post(f"/api/employees/{employee.id}/thread/new", json={})
        assert r.status_code == 404
        assert (await _thread(mapp, employee.chat_thread_id)).archived_at is None
    finally:
        await a.aclose()
        await b.aclose()


async def test_get_thread_returns_new_thread(mapp):
    c, owner = await _client(mapp)
    try:
        employee = await _employee(mapp, owner)
        old = employee.chat_thread_id
        async with mapp.state.sessionmaker() as db:
            await jobs.post_message(db, mapp.state.settings, old, "text", {"text": "hello"})
            await db.commit()
        assert len((await c.get(f"/api/employees/{employee.id}/thread")).json()["messages"]) == 1
        new = (await c.post(f"/api/employees/{employee.id}/thread/new", json={})).json()["id"]
        got = (await c.get(f"/api/employees/{employee.id}/thread")).json()
        assert got["id"] == new and got["messages"] == [] and got["title"] == "Inbox helper"
        old_row = await _thread(mapp, old)
        assert old_row.archived_at is not None
        async with mapp.state.sessionmaker() as db:
            kept = (
                await db.scalars(select(AssistantMessage).where(AssistantMessage.thread_id == old))
            ).all()
        assert len(kept) == 1
        # The Assistant's own list never shows employee threads, archived or not.
        listed = (await c.get("/api/assistant/threads")).json()
        assert old not in str(listed) and new not in str(listed)
        # Starting again archives the second thread too.
        third = (await c.post(f"/api/employees/{employee.id}/thread/new", json={})).json()["id"]
        assert (await _thread(mapp, new)).archived_at is not None
        assert (await c.get(f"/api/employees/{employee.id}/thread")).json()["id"] == third
    finally:
        await c.aclose()


async def test_message_to_archived_thread_refused(mapp):
    """A tab still showing the old conversation can't start a job in it."""
    c, owner = await _client(mapp)
    try:
        employee = await _employee(mapp, owner)
        old = employee.chat_thread_id
        assert (
            await c.post(f"/api/employees/{employee.id}/thread/new", json={})
        ).status_code == 201
        r = await c.post(f"/api/assistant/threads/{old}/messages", json={"message": "Hello"})
        assert r.status_code == 409
        assert r.json()["detail"] == (
            "This conversation was closed. Reload to continue in the new one."
        )
        async with mapp.state.sessionmaker() as db:
            jobs_in_old = (
                await db.scalars(select(AssistantJob).where(AssistantJob.thread_id == old))
            ).all()
        assert jobs_in_old == []
    finally:
        await c.aclose()
