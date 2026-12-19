"""Level 10 plan 2a, final review: when a person's access to a shared AI employee ends, their
work on it ends too.

Priya owns the AI employee and shares it with her organisation; Rahul and Sam are members.
When Rahul leaves (or is removed, or the share is withdrawn), his jobs on it stop and the cards
they wait on expire at once. Should one slip through, the card can't be approved, a waiting
job doesn't resume, and an approved card's actions don't run. Rahul can always stop his own
job. Priya's own jobs, Sam's, and a collaborator's helper jobs carry on.
"""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import FETCH, SEND
from test_shared_employee_routes import (
    _connect_gmail,
    _employee,
    _ended,
    _join,
    _person,
    _say,
    _send_then_answer,
    _share,
    _waiting_approval,
)

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.config import Settings
from zerolag.connections import approvals
from zerolag.connections.executor import run_approved
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Approval, ApprovalItem
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.employees import who
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.orgs.models import Share

DBOS_DB = side_db("zerolag_dbos_test_shared_access_ends")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
NOT_AVAILABLE = "That AI employee isn't available."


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
async def running(app, kdb) -> AsyncIterator:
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


# --- helpers ----------------------------------------------------------------------------------


async def _setup(app):
    """Priya's shared employee; Rahul and Sam are members, each with Gmail."""
    priya_c, priya = await _person(app, "priya@x.io")
    rahul_c, rahul = await _person(app, "rahul@x.io")
    sam_c, sam = await _person(app, "sam@x.io")
    await _join(app, priya, rahul)
    await _join(app, priya, sam)
    employee = await _employee(app, priya)
    await _share(app, priya, employee.project_id)
    for person in (priya, rahul, sam):
        await _connect_gmail(app, person)
    return (priya_c, priya), (rahul_c, rahul), (sam_c, sam), employee


async def _rahul_waits(app, rahul_c, rahul, pid) -> tuple[str, Approval]:
    """Rahul's job on the shared employee, waiting on his card to send a mail."""
    thread = (await rahul_c.get(f"/api/employees/{pid}/thread")).json()["id"]
    _send_then_answer(app)
    job_id = await _say(rahul_c, thread, "Send Acme a hello")
    return job_id, await _waiting_approval(app, rahul)


async def _waiting_row(app, owner: str, agent: str, helper: str | None = None) -> str:
    """A waiting job row (no workflow behind it): only its stop flag is looked at."""
    async with app.state.sessionmaker() as db:
        # a hand-off thread: the person's one chat thread with it may exist already
        thread = AssistantThread(
            owner_id=owner, agent_id=agent, helper_user_id=helper, handoff=helper is None
        )
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=owner,
            agent_id=agent,
            kind="employee",
            model="m",
            status="waiting",
            max_steps=5,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json=jobs.seal([], app.state.settings),
            actor_user_id=helper,
        )
        db.add(job)
        await db.commit()
        return job.id


async def _stop_flag(app, job_id: str) -> bool:
    async with app.state.sessionmaker() as db:
        return (await db.get(AssistantJob, job_id)).stop_requested


async def _status(app, approval_id: str) -> str:
    async with app.state.sessionmaker() as db:
        return (await db.get(Approval, approval_id)).status


async def _end_access(app, how: str, priya: str, rahul: str, priya_c, rahul_c) -> None:
    if how == "left":
        assert (await rahul_c.post("/api/organisation/leave", json={})).status_code == 204
    elif how == "removed":
        r = await priya_c.delete(f"/api/organisation/members/{rahul}")
        assert r.status_code == 204, r.text
    else:  # the share withdrawn
        async with app.state.sessionmaker() as db:
            share_id = await db.scalar(select(Share.id).where(Share.owner_id == priya))
            await shares.withdraw(db, await db.get(User, priya), share_id)
            await db.commit()


async def _no_event_stop(monkeypatch) -> None:
    """As if the stop on the change were missed: only the later checks are left."""

    async def nothing(db, people):
        return []

    monkeypatch.setattr(jobs, "stop_jobs_out_of_reach", nothing)


# --- when access ends, the person's jobs on it stop -------------------------------------------


@pytest.mark.parametrize("how", ["left", "removed", "withdrawn"])
async def test_access_ending_stops_the_persons_jobs_and_expires_their_cards(running, gmail, how):
    app = running
    (priya_c, priya), (rahul_c, rahul), (sam_c, sam), employee = await _setup(app)
    pid = employee.project_id
    try:
        job_id, card = await _rahul_waits(app, rahul_c, rahul, pid)
        sams = await _waiting_row(app, sam, pid)
        priyas = await _waiting_row(app, priya, pid)
        helpers = await _waiting_row(app, priya, pid, helper=sam)
        await _end_access(app, how, priya, rahul, priya_c, rahul_c)
        assert await _status(app, card.id) == "expired"  # at once, not when the job wakes
        assert await _stop_flag(app, job_id) is True
        assert (await _ended(app, job_id)).status == "stopped"
        assert gmail.calls == []
        # the owner's own, a colleague's who still has it, and a helper's job carry on
        if how != "withdrawn":
            assert await _stop_flag(app, sams) is False
        assert await _stop_flag(app, priyas) is False
        assert await _stop_flag(app, helpers) is False
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()


async def test_withdrawing_stops_every_users_jobs_but_not_the_owners(running, gmail):
    app = running
    (priya_c, priya), (rahul_c, rahul), (sam_c, sam), employee = await _setup(app)
    pid = employee.project_id
    try:
        sams = await _waiting_row(app, sam, pid)
        priyas = await _waiting_row(app, priya, pid)
        await _end_access(app, "withdrawn", priya, rahul, priya_c, rahul_c)
        assert await _stop_flag(app, sams) is True
        assert await _stop_flag(app, priyas) is False
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()


async def test_moving_the_share_to_a_department_keeps_its_members_jobs(running, gmail):
    """Changing the audience to a department Sam is in: Sam's job carries on, Rahul's stops."""
    app = running
    (priya_c, priya), (rahul_c, rahul), (sam_c, sam), employee = await _setup(app)
    pid = employee.project_id
    try:
        sams = await _waiting_row(app, sam, pid)
        rahuls = await _waiting_row(app, rahul, pid)
        async with app.state.sessionmaker() as db:
            priya_user = await db.get(User, priya)
            dept = await orgs.create_department(db, priya_user, "Sales")
            await orgs.set_department_members(db, priya_user, dept.id, [sam])
            await db.commit()
        r = await priya_c.put(
            f"/api/agents/{pid}/shares",
            json={"audience": {"department_id": dept.id}},
        )
        assert r.status_code == 200, r.text
        assert await _stop_flag(app, sams) is False
        assert await _stop_flag(app, rahuls) is True
        # and leaving the department ends Sam's too
        async with app.state.sessionmaker() as db:
            await orgs.set_department_members(db, await db.get(User, priya), dept.id, [])
            await db.commit()
        assert await _stop_flag(app, sams) is True
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()


# --- should a job slip through: no approving, no resuming, no running -------------------------


@pytest.mark.parametrize(
    ("how", "status", "detail"),
    [("left", 404, NOT_AVAILABLE), ("withdrawn", 409, who.SHARED_AWAY)],
)
async def test_a_card_cant_be_approved_once_access_ends(
    running, gmail, monkeypatch, how, status, detail
):
    app = running
    (priya_c, priya), (rahul_c, rahul), (sam_c, _sam), employee = await _setup(app)
    pid = employee.project_id
    try:
        job_id, card = await _rahul_waits(app, rahul_c, rahul, pid)
        await _no_event_stop(monkeypatch)
        await _end_access(app, how, priya, rahul, priya_c, rahul_c)
        assert await _status(app, card.id) == "pending"  # the stop on the change was missed
        monkeypatch.undo()
        r = await rahul_c.post(f"/api/approvals/{card.id}/decision", json={"approve": True})
        assert (r.status_code, r.json()["detail"]) == (status, detail)
        assert await _status(app, card.id) == "expired"
        assert (await _ended(app, job_id)).status == "stopped"
        await asyncio.sleep(0.3)
        assert gmail.calls == []
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()


async def test_a_waiting_job_doesnt_resume_and_an_approved_card_doesnt_run(
    running, gmail, monkeypatch
):
    """The card approved just before the share went (the decision passed its check), then the
    stop on the change missed: its actions don't run, and the job doesn't resume."""
    app = running
    (priya_c, priya), (rahul_c, rahul), (sam_c, _sam), employee = await _setup(app)
    pid = employee.project_id
    try:
        job_id, card = await _rahul_waits(app, rahul_c, rahul, pid)
        await _no_event_stop(monkeypatch)
        await _end_access(app, "withdrawn", priya, rahul, priya_c, rahul_c)
        async with app.state.sessionmaker() as db:
            await approvals.decide(db, rahul, card.id, approve=True, settings=app.state.settings)
            await db.commit()
        await run_approved(app, card.id)
        assert gmail.calls == []
        async with app.state.sessionmaker() as db:
            item = await db.scalar(select(ApprovalItem).where(ApprovalItem.approval_id == card.id))
        assert (item.status, item.error) == ("error", who.SHARED_AWAY)
        job = await _ended(app, job_id)
        assert job.status == "stopped"
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()


@pytest.mark.parametrize("how", ["left", "withdrawn"])
async def test_a_person_can_always_stop_their_own_job(running, gmail, monkeypatch, how):
    app = running
    (priya_c, priya), (rahul_c, rahul), (sam_c, _sam), employee = await _setup(app)
    pid = employee.project_id
    try:
        job_id, _card = await _rahul_waits(app, rahul_c, rahul, pid)
        await _no_event_stop(monkeypatch)
        await _end_access(app, how, priya, rahul, priya_c, rahul_c)
        # nobody else stops it: not the owner, not a colleague
        assert (
            await priya_c.post(f"/api/assistant/jobs/{job_id}/stop", json={})
        ).status_code == 404
        assert (await sam_c.post(f"/api/assistant/jobs/{job_id}/stop", json={})).status_code == 404
        r = await rahul_c.post(f"/api/assistant/jobs/{job_id}/stop", json={})
        assert r.status_code == 204, r.text
        assert (await _ended(app, job_id)).status == "stopped"
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()
