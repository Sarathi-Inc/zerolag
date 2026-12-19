"""Level 10 plan 2a, Task 4: routines per person.

Rahul uses Priya's AI employee through a use share. Each of its routines starts off for him;
he turns one on for himself (`PUT /api/employees/{project_id}/routines/{key}/me`) and it then
runs as him: his token, his Gmail connection for polls, his own cursor and his own routine
thread. Priya's routine state stays on her `employee_routines` rows, untouched. Once his
access is gone, the tick stops his routines and starts nothing.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import Script, use
from test_employee_routines import MONDAY_8_IST, SATURDAY, Mailbox
from test_shared_employee_routes import _connect_gmail, _employee, _join, _person, _share

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.config import Settings
from zerolag.employees import routines, who
from zerolag.employees.models import EmployeeRoutine, EmployeeRoutinePerson
from zerolag.orgs import shares
from zerolag.proxy.tokens import ModelToken

DBOS_DB = side_db("zerolag_dbos_test_shared_routines")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}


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
    Script(app, [use("final_answer", {"text": "Done."})])
    yield app
    await jobs.shutdown()


@pytest.fixture
def mailbox(app) -> Mailbox:
    box = Mailbox()
    app.state.connection_providers = {"composio": box}
    return box


# --- helpers ----------------------------------------------------------------------------------


async def _setup(app):
    """Priya owns the employee (a weekly schedule and a new-mail routine) and shares it with
    her organisation; Rahul is a member."""
    priya_c, priya = await _person(app, "priya@x.io")
    rahul_c, rahul = await _person(app, "rahul@x.io")
    await _join(app, priya, rahul)
    employee = await _employee(app, priya)
    share_id = await _share(app, priya, employee.project_id)
    return (priya_c, priya), (rahul_c, rahul), employee, share_id


async def _owner_row(app, employee, key: str) -> EmployeeRoutine:
    async with app.state.sessionmaker() as db:
        return await db.scalar(
            select(EmployeeRoutine).where(
                EmployeeRoutine.employee_id == employee.id, EmployeeRoutine.key == key
            )
        )


def _state(row: EmployeeRoutine) -> tuple:
    return (
        row.enabled,
        row.cursor_json,
        row.next_run_at,
        row.last_run_at,
        row.last_job_id,
        row.last_outcome,
    )


async def _person_rows(app, person: str) -> list[EmployeeRoutinePerson]:
    async with app.state.sessionmaker() as db:
        return list(
            (
                await db.scalars(
                    select(EmployeeRoutinePerson).where(EmployeeRoutinePerson.owner_id == person)
                )
            ).all()
        )


async def _jobs_of(app, owner_id: str) -> list[AssistantJob]:
    async with app.state.sessionmaker() as db:
        return list(
            (
                await db.scalars(
                    select(AssistantJob)
                    .where(AssistantJob.owner_id == owner_id)
                    .order_by(AssistantJob.created_at)
                )
            ).all()
        )


async def _switch(c, project_id: str, key: str, enabled: bool) -> dict:
    r = await c.put(f"/api/employees/{project_id}/routines/{key}/me", json={"enabled": enabled})
    assert r.status_code == 200, r.text
    return r.json()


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


# --- tests ------------------------------------------------------------------------------------


async def test_user_routines_start_off(running, mailbox):
    app = running
    (priya_c, priya), (rahul_c, rahul), employee, _share_id = await _setup(app)
    await _connect_gmail(app, priya)
    await _connect_gmail(app, rahul)
    try:
        d = (await rahul_c.get(f"/api/employees/{employee.project_id}")).json()
        assert d["access"] == "use"
        mine = {r["key"]: r for r in d["routines"]}
        assert set(mine) == {"weekly", "new_mail"}
        for r in mine.values():
            assert r["enabled"] is False
            assert r["next_run_at"] is None and r["last_run_at"] is None
            assert r["last_outcome"] is None and r["thread_id"] is None
        assert mine["weekly"]["name"] == "Weekly summary"
        assert mine["weekly"]["cron"] == "0 8 * * 1"
        assert mine["weekly"]["timezone"] == "Asia/Kolkata"
        assert mine["new_mail"]["kind"] == "new_mail"

        # Priya's routines run on the tick; nothing runs, or polls, as Rahul.
        weekly = await _owner_row(app, employee, "weekly")
        async with app.state.sessionmaker() as db:
            await db.execute(
                update(EmployeeRoutine)
                .where(EmployeeRoutine.id == weekly.id)
                .values(next_run_at=MONDAY_8_IST)
            )
            await db.commit()
        await routines.tick(app, MONDAY_8_IST + timedelta(seconds=5))
        await routines.tick(app, MONDAY_8_IST + timedelta(minutes=6))
        assert len(await _jobs_of(app, priya)) == 1
        assert await _jobs_of(app, rahul) == []
        assert all(owner == priya for owner, *_ in mailbox.calls)
        assert all(r.enabled is False for r in await _person_rows(app, rahul))
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_enabled_user_routine_runs_as_user_with_own_cursor(running, mailbox):
    app = running
    (priya_c, priya), (rahul_c, rahul), employee, _share_id = await _setup(app)
    await _connect_gmail(app, priya)
    await _connect_gmail(app, rahul)
    pid = employee.project_id
    try:
        owner_new_mail = await _owner_row(app, employee, "new_mail")
        # Priya turns her own new-mail routine off: her row must stay exactly as it is.
        r = await priya_c.post(
            f"/api/employees/routines/{owner_new_mail.id}/enabled", json={"enabled": False}
        )
        assert r.status_code == 200
        before = _state(await _owner_row(app, employee, "new_mail"))

        on = await _switch(rahul_c, pid, "new_mail", True)
        assert on["key"] == "new_mail" and on["enabled"] is True
        assert on["thread_id"] is not None
        async with app.state.sessionmaker() as db:
            thread = await db.get(AssistantThread, on["thread_id"])
        assert thread.owner_id == rahul and thread.agent_id == pid
        assert thread.routine_id == owner_new_mail.id
        assert thread.title == "Routine: New mail"

        t0 = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
        await routines.tick(app, t0)  # Rahul's first poll: watching from now on
        (row,) = await _person_rows(app, rahul)
        assert row.cursor_json["after"] == int(t0.timestamp())
        assert row.last_outcome == routines.FIRST_POLL

        base = int(t0.timestamp())
        mailbox.mail = [("m1", base + 10), ("m2", base + 20)]
        await routines.tick(app, t0 + timedelta(minutes=5))
        (job,) = await _jobs_of(app, rahul)
        assert job.thread_id == thread.id and job.agent_id == pid
        assert job.kind == "employee"
        job = await _ended(app, job.id)
        assert job.status == "done", job.error
        (row,) = await _person_rows(app, rahul)
        assert row.last_job_id == job.id
        assert row.last_outcome == routines.started(2)
        assert set(row.cursor_json["handed"]) == {"m1", "m2"}

        # Gmail was read through Rahul's connection, with Rahul's own poll token.
        assert mailbox.fetches()
        assert {owner for owner, *_ in mailbox.calls} == {rahul}
        async with app.state.sessionmaker() as db:
            poll_tokens = (
                await db.scalars(
                    select(ModelToken).where(
                        ModelToken.agent_id == pid, ModelToken.name == "Employee mail check"
                    )
                )
            ).all()
        assert poll_tokens and {t.owner_id for t in poll_tokens} == {rahul}

        # Priya's routine row is untouched; she has no job.
        assert _state(await _owner_row(app, employee, "new_mail")) == before
        assert await _jobs_of(app, priya) == []

        # He sees his own state; Priya's view keeps hers (her thread, her state).
        d = (await rahul_c.get(f"/api/employees/{pid}")).json()
        mine = {r["key"]: r for r in d["routines"]}
        assert mine["new_mail"]["enabled"] is True
        assert mine["new_mail"]["last_job_id"] == job.id
        assert mine["new_mail"]["thread_id"] == thread.id
        assert mine["weekly"]["enabled"] is False
        d = (await priya_c.get(f"/api/employees/{employee.id}")).json()
        theirs = {r["key"]: r for r in d["routines"]}
        assert theirs["new_mail"]["enabled"] is False
        assert theirs["new_mail"]["last_job_id"] is None
        assert theirs["new_mail"]["thread_id"] != thread.id

        # Off again: no more polls as him.
        off = await _switch(rahul_c, pid, "new_mail", False)
        assert off["enabled"] is False
        calls = len(mailbox.calls)
        mailbox.mail.append(("m3", base + 400))
        await routines.tick(app, t0 + timedelta(minutes=30))
        assert len(mailbox.calls) == calls
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_withdrawn_share_stops_user_routines(running, mailbox):
    app = running
    (priya_c, priya), (rahul_c, rahul), employee, share_id = await _setup(app)
    pid = employee.project_id
    try:
        await _switch(rahul_c, pid, "weekly", True)
        await routines.tick(app, SATURDAY)
        (row,) = await _person_rows(app, rahul)
        assert row.enabled is True and row.next_run_at == MONDAY_8_IST

        async with app.state.sessionmaker() as db:
            await shares.withdraw(db, await db.get(User, priya), share_id)
            await db.commit()
        await routines.tick(app, MONDAY_8_IST + timedelta(seconds=5))
        assert await _jobs_of(app, rahul) == []
        (row,) = await _person_rows(app, rahul)
        assert row.enabled is False
        assert row.last_outcome == who.SHARED_AWAY

        # Shared again: it stays off until he turns it on himself.
        await _share(app, priya, pid)
        await routines.tick(app, MONDAY_8_IST + timedelta(days=7, seconds=5))
        assert await _jobs_of(app, rahul) == []
        mine = {
            r["key"]: r for r in (await rahul_c.get(f"/api/employees/{pid}")).json()["routines"]
        }
        assert mine["weekly"]["enabled"] is False
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_withdrawn_share_refuses_the_switch(running, mailbox):
    app = running
    (priya_c, priya), (rahul_c, rahul), employee, share_id = await _setup(app)
    sam_c, _sam = await _person(app, "sam@x.io")
    pid = employee.project_id
    try:
        # Someone it isn't shared with: not found, and no row is made.
        r = await sam_c.put(f"/api/employees/{pid}/routines/weekly/me", json={"enabled": True})
        assert r.status_code == 404
        # The owner's own routines are switched by their own route, never this one.
        r = await priya_c.put(f"/api/employees/{pid}/routines/weekly/me", json={"enabled": True})
        assert r.status_code == 404
        # An unknown routine: not found.
        r = await rahul_c.put(f"/api/employees/{pid}/routines/nope/me", json={"enabled": True})
        assert r.status_code == 404
        await _switch(rahul_c, pid, "weekly", True)
        async with app.state.sessionmaker() as db:
            await shares.withdraw(db, await db.get(User, priya), share_id)
            await db.commit()
        r = await rahul_c.put(f"/api/employees/{pid}/routines/weekly/me", json={"enabled": True})
        assert r.status_code in (404, 409)
        assert [row.owner_id for row in await _person_rows(app, rahul)] == [rahul]
        async with app.state.sessionmaker() as db:
            assert (
                await db.scalar(
                    select(EmployeeRoutinePerson).where(EmployeeRoutinePerson.owner_id != rahul)
                )
                is None
            )
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()
        await sam_c.aclose()


async def test_owner_routines_unchanged(running, mailbox):
    app = running
    (priya_c, priya), (rahul_c, rahul), employee, _share_id = await _setup(app)
    pid = employee.project_id
    try:
        await _switch(rahul_c, pid, "weekly", True)
        await routines.tick(app, SATURDAY)  # both get their first time
        owner_weekly = await _owner_row(app, employee, "weekly")
        assert owner_weekly.enabled is True and owner_weekly.next_run_at == MONDAY_8_IST

        await routines.tick(app, MONDAY_8_IST + timedelta(seconds=5))
        (priya_job,) = await _jobs_of(app, priya)
        (rahul_job,) = await _jobs_of(app, rahul)
        assert priya_job.thread_id != rahul_job.thread_id
        async with app.state.sessionmaker() as db:
            p_thread = await db.get(AssistantThread, priya_job.thread_id)
            r_thread = await db.get(AssistantThread, rahul_job.thread_id)
        assert p_thread.owner_id == priya and r_thread.owner_id == rahul
        assert p_thread.routine_id == r_thread.routine_id == owner_weekly.id
        await _ended(app, priya_job.id)
        await _ended(app, rahul_job.id)

        owner_weekly = await _owner_row(app, employee, "weekly")
        assert owner_weekly.last_job_id == priya_job.id
        assert owner_weekly.next_run_at == MONDAY_8_IST + timedelta(days=7)
        (row,) = await _person_rows(app, rahul)
        assert row.last_job_id == rahul_job.id

        # Rahul turning his off leaves Priya's on; Priya's view shows her own thread and runs.
        await _switch(rahul_c, pid, "weekly", False)
        owner_weekly = await _owner_row(app, employee, "weekly")
        assert owner_weekly.enabled is True
        d = (await priya_c.get(f"/api/employees/{employee.id}")).json()
        weekly = {r["key"]: r for r in d["routines"]}["weekly"]
        assert weekly["thread_id"] == p_thread.id and weekly["enabled"] is True
        assert [run["job_id"] for run in d["runs"]] == [priya_job.id]
        d = (await rahul_c.get(f"/api/employees/{pid}")).json()
        assert [run["job_id"] for run in d["runs"]] == [rahul_job.id]

        # Priya pausing the employee stops everyone's routines; resuming reschedules both.
        assert (
            await priya_c.post(f"/api/employees/{employee.id}/pause", json={})
        ).status_code == 200
        await _switch(rahul_c, pid, "weekly", True)
        await routines.tick(app, MONDAY_8_IST + timedelta(days=7, seconds=5))
        assert len(await _jobs_of(app, rahul)) == 1
        assert (
            await priya_c.post(f"/api/employees/{employee.id}/resume", json={})
        ).status_code == 200
        (row,) = await _person_rows(app, rahul)
        assert row.next_run_at is None
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()
