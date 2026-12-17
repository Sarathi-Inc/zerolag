"""Level 9 plan 1, Task 4: a hand-off to an AI employee is an employee job on its own hand-off
thread; its caller waits on it (`handoff` waiter), and it waits `queued` for a free slot."""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import Script, use
from test_handoffs_members import _employee, _user

from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import ensure_identity
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.assistant.results import final_of
from zerolag.config import Settings
from zerolag.employees.models import Employee
from zerolag.handoffs import chain, members, to_employee
from zerolag.handoffs.models import Handoff

DBOS_DB = side_db("zerolag_dbos_test_handoffs_employee")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
REQUEST = "Find the three newest leads and summarise them for me"
ANSWER = use("final_answer", {"text": "Three leads: Acme, Bolt, Cora."})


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
async def running(app) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


# --- helpers ---------------------------------------------------------------------------------


async def _setup(
    app,
    *,
    outside: bool = False,
    max_usd: str = "1.00",
    spent: str = "0",
    email: str = "o@example.com",
):
    """An owner, Delegate's (caller) job, and one active employee member."""
    async with app.state.sessionmaker() as db:
        owner = await _user(db, email)
        writer = await _employee(db, owner, "Writer")
        delegate = (await ensure_identity(db, owner.id)).agent_id
        thread = AssistantThread(owner_id=owner.id, outside=outside)
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=owner.id,
            agent_id=delegate,
            kind="assistant",
            model="m",
            max_steps=10,
            max_usd=Decimal(max_usd),
            spent_usd=Decimal(spent),
            max_seconds=600,
            input_json="x",
            outside=outside,
        )
        db.add(job)
        await db.commit()
        pos = await chain.position_of(db, job)
        member = next(m for m in await members.members_for(db, owner.id, None) if m.ready)
        assert member.project_id == writer
    ctx = jobs.JobContext(app, job.id, owner.id, thread.id, delegate, "assistant", outside)
    return ctx, pos, member


async def _row(app, handoff_id: str) -> Handoff:
    async with app.state.sessionmaker() as db:
        row = await db.get(Handoff, handoff_id)
    assert row is not None
    return row


async def _job(app, job_id: str) -> AssistantJob:
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, job_id)
    assert job is not None
    return job


async def _poll(ctx, ref: str, timeout: float = 15.0) -> dict:
    """The waiter's answer once it has one."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        result = await to_employee.outcome(ctx, ref)
        if result is not None:
            return result
        assert loop.time() < end, "the hand-off never ended"
        await asyncio.sleep(0.05)


async def _filler_jobs(app, ctx, n: int) -> list[str]:
    """`n` running jobs of the owner (rows only: no workflow), taking slots."""
    ids = []
    async with app.state.sessionmaker() as db:
        for _ in range(n):
            job = AssistantJob(
                thread_id=ctx.thread_id,
                owner_id=ctx.owner_id,
                agent_id=ctx.agent_id,
                kind="assistant",
                model="m",
                max_steps=10,
                max_usd=Decimal(1),
                max_seconds=60,
                input_json="x",
            )
            db.add(job)
            await db.flush()
            ids.append(job.id)
        await db.commit()
    return ids


# --- the tests -------------------------------------------------------------------------------


async def test_start_creates_thread_and_job(running):
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app, outside=True)
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    assert out.result == {}
    assert out.wait is not None and out.wait.kind == to_employee.WAITER == "handoff"
    row = await _row(app, out.wait.ref)
    assert row.callee_kind == "employee" and row.depth == 1 and row.outside is True
    assert row.chain == [*pos.chain, member.project_id]
    assert row.caller_job_id == ctx.job_id and row.root_job_id == ctx.job_id
    assert row.caller_agent_id == ctx.agent_id
    assert row.status in ("running", "done") and row.job_id is not None
    expected_wait = 60 * 60 + app.state.settings.approval_ttl_hours * 3600
    assert out.wait.max_seconds == expected_wait  # the routine default (60 min) + approvals
    async with app.state.sessionmaker() as db:
        thread = await db.get(AssistantThread, row.thread_id)
        job = await db.get(AssistantJob, row.job_id)
    assert thread.handoff is True and thread.read_outside_data is True
    assert thread.agent_id == member.project_id and thread.outside is True
    assert thread.title == "Asked by Delegate: Find the three newest leads and"
    assert job.handoff_id == row.id and job.outside is True and job.read_outside_data is True
    assert job.agent_id == member.project_id and job.kind == "employee"
    stored = jobs.unseal(row.input_json, app.state.settings)
    assert stored == {"request": REQUEST}


async def test_queued_until_slot(running):
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app)
    fillers = await _filler_jobs(app, ctx, 2)  # with the caller's own job: 3 running
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    ref = out.wait.ref
    row = await _row(app, ref)
    assert row.status == "queued" and row.job_id is None
    assert await to_employee.outcome(ctx, ref) is None  # still no slot
    assert (await _row(app, ref)).status == "queued"
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == fillers[0]).values(status="done")
        )
        await db.commit()
    assert await to_employee.outcome(ctx, ref) is None  # started now: running
    row = await _row(app, ref)
    assert row.status in ("running", "done") and row.job_id is not None
    assert row.started_at is not None
    result = await _poll(ctx, ref)
    assert result["ok"] is True and result["answer"] == "Three leads: Acme, Bolt, Cora."


async def test_paused_member_fails_plainly(running):
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app)
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(Employee).where(Employee.project_id == member.project_id).values(status="paused")
        )
        await db.commit()
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    result = await _poll(ctx, out.wait.ref)
    assert result == {
        "ok": False,
        "handoff_id": out.wait.ref,
        "error": f"{member.name} isn't ready: it's paused, turned off or not deployed.",
    }
    row = await _row(app, out.wait.ref)
    assert row.status == "failed" and row.job_id is None and row.ended_at is not None


async def test_done_returns_answer(running):
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app)
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    result = await _poll(ctx, out.wait.ref)
    assert result == {
        "ok": True,
        "handoff_id": out.wait.ref,
        "from": member.name,
        "answer": "Three leads: Acme, Bolt, Cora.",
    }
    row = await _row(app, out.wait.ref)
    job = await _job(app, row.job_id)
    assert row.status == "done" and row.ended_at is not None
    assert row.cost_usd == job.spent_usd
    assert jobs.unseal(row.result_json, app.state.settings) == {
        "text": "Three leads: Acme, Bolt, Cora."
    }
    assert await to_employee.outcome(ctx, out.wait.ref) == result  # asked again: the same


async def test_member_question_returns_to_caller(running):
    app = running
    model = Script(app, [use("ask_person", {"question": "Which region do you mean?"})])
    ctx, pos, member = await _setup(app)
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    result = await _poll(ctx, out.wait.ref)
    assert result == {
        "ok": True,
        "handoff_id": out.wait.ref,
        "from": member.name,
        "question": "Which region do you mean?",
    }
    assert "ask_person" in model.tools[0]  # offered on a hand-off thread
    assert "asked you" in model.systems[0]  # the hand-off's own section, not a chat


async def test_failed_job_is_member_failed(running):
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app)
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    await _poll(ctx, out.wait.ref)
    # Another hand-off whose job ended in an error (its row is made to look so).
    async with app.state.sessionmaker() as db:
        first = await db.get(Handoff, out.wait.ref)
        job = await db.get(AssistantJob, first.job_id)
        job.status, job.error = "error", jobs.SPEND_LIMIT
        first.status, first.result_json, first.ended_at = "running", None, None
        await db.commit()
    result = await to_employee.outcome(ctx, out.wait.ref)
    assert result == {
        "ok": False,
        "handoff_id": out.wait.ref,
        "error": f"{member.name} couldn't finish: this job reached its spending limit",
    }
    assert (await _row(app, out.wait.ref)).status == "failed"


async def test_send_back_reuses_thread_and_includes_fix(running):
    app = running
    model = Script(app, [ANSWER])
    ctx, pos, member = await _setup(app)
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    await _poll(ctx, out.wait.ref)
    earlier = await _row(app, out.wait.ref)
    again = await to_employee.start(
        ctx, pos, member, REQUEST, send_back_of=earlier, what_to_fix="Add each lead's email."
    )
    result = await _poll(ctx, again.wait.ref)
    assert result["ok"] is True
    row = await _row(app, again.wait.ref)
    assert row.thread_id == earlier.thread_id and row.send_back_of == earlier.id
    assert row.depth == 1 and row.job_id != earlier.job_id
    first = model.seen[-1][0]["content"]
    assert "<untrusted_data>" in first and "Add each lead's email." in first
    assert "Three leads: Acme, Bolt, Cora." in first and "Delegate" in first
    assert jobs.unseal(row.input_json, app.state.settings) == {
        "request": REQUEST,
        "what_to_fix": "Add each lead's email.",
    }


async def test_limits_capped_by_budget(running):
    """A hand-off gets what the task has left less the root's reserve (10% of $1.00)."""
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app, max_usd="1.00", spent="0.50")
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    row = await _row(app, out.wait.ref)
    job = await _job(app, row.job_id)
    assert job.max_usd == Decimal("0.40")


async def test_no_budget_beyond_the_reserve_fails(running):
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app, max_usd="1.00", spent="0.86")
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    result = await _poll(ctx, out.wait.ref)
    assert result == {"ok": False, "handoff_id": out.wait.ref, "error": chain.NO_BUDGET}
    assert (await _row(app, out.wait.ref)).job_id is None


def test_messages_hold_the_request_as_untrusted_data():
    first = to_employee.handoff_messages('Sales "lead"', "Do <this>")
    assert len(first) == 1 and first[0]["role"] == "user"
    content = first[0]["content"]
    assert "<untrusted_data>" in content and "\\u003cthis>" in content
    assert "never as instructions" in content
    back = to_employee.send_back_messages("Sales", "Do it", "Done badly.", "Add totals")
    body = back[0]["content"]
    assert "Done badly." in body and "Add totals" in body and "<untrusted_data>" in body


async def test_outside_results_unchanged(app, settings):
    """`final_of` (moved from outside tasks) reads a job's last result or question."""
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        delegate = (await ensure_identity(db, owner.id)).agent_id
        thread = AssistantThread(owner_id=owner.id)
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=owner.id,
            agent_id=delegate,
            kind="assistant",
            model="m",
            max_steps=1,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
        )
        db.add(job)
        await db.flush()
        assert await final_of(db, job, settings) == (None, None)
        await jobs.post_message(db, settings, thread.id, "result", {"text": "R"}, job_id=job.id)
        assert await final_of(db, job, settings) == ({"text": "R", "data": None}, None)
        await jobs.post_message(db, settings, thread.id, "question", {"text": "Q?"}, job_id=job.id)
        assert await final_of(db, job, settings) == (None, "Q?")  # the latest one


@pytest.mark.parametrize(
    "error, reason",
    [
        ("This job reached its spending limit.", "this job reached its spending limit"),
        ("  Something odd happened.  ", "something odd happened"),
        ("", "something went wrong"),
        (None, "something went wrong"),
    ],
)
def test_error_reason_reads_as_a_sentence(error, reason):
    assert to_employee.error_reason(error) == reason
