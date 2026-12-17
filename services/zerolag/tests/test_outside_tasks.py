"""Outside access, Task 6: outside tasks are created, queued fairly, followed through their
job's observer, cancelled and expired."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, Script, use
from test_employees import _employee, _messages
from test_memory_jobs import FINAL, _owner
from test_outside_trust import KB_PLAN, _card, _decide, _write

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.config import Settings
from zerolag.connections.executor import run_approved
from zerolag.employees.spec import routine_limits
from zerolag.ids import new_id
from zerolag.outside import keys
from zerolag.outside import tasks as ot
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import EmployeeTask, EmployeeTaskEvent, WebhookDelivery

DBOS_DB = side_db("zerolag_dbos_test_outside_tasks")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
HOOK = "https://hooks.example.com/zerolag"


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
async def running_app(app) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


async def _outside(app, plan: dict | None = None, key_name: str = "Zapier"):
    owner, _ = await _owner(app)
    employee = await _employee(app, owner, plan)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, owner, employee.project_id, app.state.settings)
        key, _plaintext = await keys.create_key(db, owner, employee.project_id, key_name)
        await db.commit()
        employee = await keys.owned_employee(db, owner, employee.project_id)
    return employee, key


@pytest_asyncio.fixture
async def outside_employee(running_app):
    return await _outside(running_app)


def gate(app, *turns) -> asyncio.Event:
    """The scripted model, but every model call waits until the returned event is set."""
    script = Script(app, *turns)
    opened = asyncio.Event()

    def caller(app_, plaintext: str):
        call = script.caller(app_, plaintext)

        async def held(*args):
            await opened.wait()
            return await call(*args)

        return held

    app.state.assistant_model_caller = caller
    return opened


async def _create(app, employee, key, request: str = "Sort the new leads please.", **kw):
    args = {"data": None, "limits": None, "webhook_url": None, "idempotency_key": None} | kw
    return await ot.create_task(app, employee, key, input=request, **args)


async def _task(app, task_id: str) -> EmployeeTask:
    async with app.state.sessionmaker() as db:
        task = await db.get(EmployeeTask, task_id)
    assert task is not None
    return task


async def _until(app, task_id: str, *statuses: str, timeout: float = 15.0) -> EmployeeTask:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        task = await _task(app, task_id)
        if task.status in statuses:
            return task
        assert loop.time() < end, f"task is {task.status}"
        await asyncio.sleep(0.05)


async def _events(app, task_id: str) -> list[tuple[int, str, dict]]:
    async with app.state.sessionmaker() as db:
        rows = (
            await db.scalars(
                select(EmployeeTaskEvent)
                .where(EmployeeTaskEvent.task_id == task_id)
                .order_by(EmployeeTaskEvent.seq)
            )
        ).all()
    return [(r.seq, r.kind, r.body_json) for r in rows]


async def _deliveries(app, task_id: str) -> list[str]:
    async with app.state.sessionmaker() as db:
        return list(
            (
                await db.scalars(
                    select(WebhookDelivery.event)
                    .where(WebhookDelivery.task_id == task_id)
                    .order_by(WebhookDelivery.next_attempt_at)
                )
            ).all()
        )


async def _job(app, job_id: str) -> AssistantJob:
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, job_id)
    assert job is not None
    return job


# --- the tests -----------------------------------------------------------------------------------


def test_key_names_and_titles_are_one_plain_line():
    name = 'Zap\n"<ier>"\x07\tx' + "y" * 100
    label = ot.key_label(name)
    assert label.startswith("Zap ier x")
    assert len(label) <= 60
    assert not any(c in label for c in '<>"\n\t\x07')
    assert ot.title_for("Sort\nthe   new leads <now> please and thanks") == (
        "From outside: Sort the new leads now please"
    )


async def test_a_task_starts_at_once_and_succeeds_with_the_answer(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    model = Script(app, [FINAL])
    task = await _create(app, employee, key, data={"lead": 7})
    assert task.status in ("running", "succeeded")
    assert task.thread_id is not None and task.job_id is not None
    done = await _until(app, task.id, "succeeded")
    view = await ot.view(app, done)
    assert view["status"] == "succeeded"
    assert view["result"] == {"text": "Done.", "data": None}
    assert view["error"] is None and view["approvals"] == [] and view["waiting_for"] is None
    assert view["started_at"] and view["ended_at"] and view["cost_usd"] == 0.0
    async with app.state.sessionmaker() as db:
        thread = await db.get(AssistantThread, done.thread_id)
    assert thread.outside and thread.agent_id == employee.project_id
    assert thread.title == "From outside: Sort the new leads please."
    kind, body = (await _messages(app, done.thread_id))[0]
    assert (kind, body) == ("text", {"text": "From outside: Sort the new leads please."})
    first = model.seen[0][0]["content"]
    assert '("Zapier")' in first and '"lead": 7' in first and "<untrusted_data>" in first
    assert await _deliveries(app, task.id) == []  # no webhook_url: nothing to send


async def test_a_third_task_queues_and_starts_when_a_slot_frees(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    opened = gate(app, [FINAL])
    first = await _create(app, employee, key, "one")
    second = await _create(app, employee, key, "two")
    third = await _create(app, employee, key, "three")
    assert (first.status, second.status, third.status) == ("running", "running", "queued")
    assert third.thread_id is None and third.job_id is None
    async with app.state.sessionmaker() as db:  # the refused start left no thread behind
        outside_threads = await db.scalar(
            select(func.count()).select_from(AssistantThread).where(AssistantThread.outside)
        )
    assert outside_threads == 2
    opened.set()
    for task in (first, second, third):  # the third starts when a job ends, no tick needed
        assert (await _until(app, task.id, "succeeded")).status == "succeeded"


async def test_fifty_queued_then_the_next_is_refused_429(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    sealed = jobs.seal({"input": "x", "data": None}, app.state.settings)
    async with app.state.sessionmaker() as db:
        for _ in range(ot.MAX_QUEUED):
            db.add(
                EmployeeTask(
                    id=new_id("etk"),
                    employee_id=employee.id,
                    owner_id=employee.owner_id,
                    key_id=key.id,
                    input_json=sealed,
                    limits_json=ot.task_limits(None, app.state.settings),
                )
            )
        await db.commit()
    with pytest.raises(OutsideRefused) as refused:
        await _create(app, employee, key)
    assert refused.value.status == 429
    assert refused.value.sentence == "This AI employee has too many tasks waiting. Try again later."
    assert refused.value.retry_after == 60
    async with app.state.sessionmaker() as db:
        count = await db.scalar(select(func.count()).select_from(EmployeeTask))
    assert count == ot.MAX_QUEUED


async def test_a_task_queued_for_24_hours_expires(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    opened = gate(app, [FINAL])
    busy = [await _create(app, employee, key, f"busy {i}", webhook_url=HOOK) for i in range(2)]
    queued = await _create(app, employee, key, "wait for me", webhook_url=HOOK)
    assert queued.status == "queued"
    await ot.drain(app, queued.created_at + timedelta(hours=23, minutes=59))
    assert (await _task(app, queued.id)).status == "queued"
    await ot.drain(app, queued.created_at + timedelta(hours=24, minutes=1))
    expired = await _task(app, queued.id)
    assert expired.status == "expired" and expired.ended_at is not None
    view = await ot.view(app, expired)
    assert view["error"] == "This task waited 24 hours without starting."
    assert view["result"] is None
    assert [(k, b["status"]) for _, k, b in await _events(app, queued.id)] == [
        ("status", "queued"),
        ("status", "expired"),
    ]
    assert await _deliveries(app, queued.id) == ["ended"]
    assert [(await _task(app, t.id)).status for t in busy] == ["running", "running"]
    opened.set()
    for task in busy:
        await _until(app, task.id, "succeeded")


async def test_concurrent_requests_with_one_idempotency_key_make_one_task(
    running_app, outside_employee
):
    app = running_app
    employee, key = outside_employee
    Script(app, [FINAL])
    made = await asyncio.gather(
        *[_create(app, employee, key, idempotency_key="order-42") for _ in range(6)]
    )
    assert len({t.id for t in made}) == 1
    async with app.state.sessionmaker() as db:
        count = await db.scalar(select(func.count()).select_from(EmployeeTask))
        job_count = await db.scalar(select(func.count()).select_from(AssistantJob))
    assert count == 1 and job_count == 1
    await _until(app, made[0].id, "succeeded")
    again = await _create(app, employee, key, "something else", idempotency_key="order-42")
    assert again.id == made[0].id


@pytest_asyncio.fixture
async def krunning(running_app, kdb) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.retrieve.rerank import PassThroughReranker

    ingest.runtime(running_app).reranker = PassThroughReranker()
    yield running_app
    await ingest.stop_jobs(running_app)


async def test_a_task_waiting_on_an_approval_shows_waiting_then_reports_the_decline(krunning):
    app = krunning
    employee, key = await _outside(app, KB_PLAN)
    Script(app, [PLAN], [_write()], [FINAL])
    task = await _create(app, employee, key, "Save the Acme note.", webhook_url=HOOK)
    waiting = await _until(app, task.id, "waiting")
    view = await ot.view(app, waiting)
    assert view["waiting_for"] == "approval"
    assert view["approvals"] == [{"title": 'Save "Acme" to Clients', "decision": "pending"}]
    assert await _deliveries(app, task.id) == ["waiting"]
    approval, _item = await _card(app, waiting.thread_id)
    await _decide(app, employee.owner_id, approval.id, approve=False)
    await run_approved(app, approval.id)
    done = await _until(app, task.id, "succeeded")
    view = await ot.view(app, done)
    assert view["status"] == "succeeded" and view["waiting_for"] is None
    assert view["approvals"] == [{"title": 'Save "Acme" to Clients', "decision": "declined"}]
    assert view["result"] == {"text": "Done.", "data": None}
    assert await _deliveries(app, task.id) == ["waiting", "ended"]
    statuses = [b["status"] for _, k, b in await _events(app, task.id) if k == "status"]
    assert statuses == ["queued", "running", "waiting", "running", "succeeded"]


async def test_cancel_a_queued_task_and_a_running_task(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    opened = gate(app, [FINAL])
    first = await _create(app, employee, key, "one")
    second = await _create(app, employee, key, "two")
    queued = await _create(app, employee, key, "three", webhook_url=HOOK)
    cancelled = await ot.cancel(app, queued)
    assert cancelled.status == "cancelled" and cancelled.job_id is None
    assert await _deliveries(app, queued.id) == ["ended"]
    asked = await ot.cancel(app, first)
    assert asked.status == "running" and asked.cancel_requested
    assert (await _job(app, first.job_id)).stop_requested
    opened.set()
    assert (await _until(app, first.id, *ot.ENDED)).status == "cancelled"
    assert (await _until(app, second.id, *ot.ENDED)).status == "succeeded"
    assert (await _task(app, queued.id)).status == "cancelled"  # never started after all


async def test_a_limit_ends_the_task_stopped(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    Script(app, [use("no_such_tool")], [FINAL])
    task = await _create(app, employee, key, limits={"max_steps": 1})
    done = await _until(app, task.id, *ot.ENDED)
    assert done.status == "stopped"
    view = await ot.view(app, done)
    assert view["error"] == jobs.STEP_LIMIT and view["result"] is None


async def test_a_failure_ends_the_task_failed(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee

    def caller(app_, plaintext):
        async def call(*args):
            raise jobs.ModelError("The model couldn't answer.")

        return call

    app.state.assistant_model_caller = caller
    task = await _create(app, employee, key)
    done = await _until(app, task.id, *ot.ENDED)
    assert done.status == "failed"
    assert (await ot.view(app, done))["error"] == "The model couldn't answer."


async def _set_employee_status(app, employee, status: str) -> None:
    async with app.state.sessionmaker() as db:
        row = await keys.owned_employee(db, employee.owner_id, employee.project_id)
        row.status = status
        await db.commit()


async def test_a_paused_employees_tasks_stay_queued_until_resumed_or_expired(
    running_app, outside_employee
):
    app = running_app
    employee, key = outside_employee
    Script(app, [FINAL])
    await _set_employee_status(app, employee, "paused")
    old = await _create(app, employee, key, "the old one")
    assert old.status == "queued" and old.thread_id is None and old.job_id is None
    await ot.drain(app, old.created_at + timedelta(hours=23))
    assert (await _task(app, old.id)).status == "queued"
    assert not await ot.try_start(app, old.id)  # direct starts wait too, no thread left
    assert (await _task(app, old.id)).thread_id is None
    await ot.drain(app, old.created_at + timedelta(hours=24, minutes=1))
    assert (await _task(app, old.id)).status == "expired"
    task = await _create(app, employee, key, "the new one")
    assert task.status == "queued"
    await _set_employee_status(app, employee, "active")
    await ot.drain(app, task.created_at)
    done = await _until(app, task.id, "succeeded")
    assert done.job_id is not None


async def test_a_task_that_cant_be_started_fails_and_the_queue_moves_on(
    running_app, outside_employee, monkeypatch
):
    app = running_app
    employee, key = outside_employee
    Script(app, [FINAL])
    await _set_employee_status(app, employee, "paused")  # queue three without starting
    broken = await _create(app, employee, key, "broken input")
    refused = await _create(app, employee, key, "start_job breaks")
    fine = await _create(app, employee, key, "fine")
    async with app.state.sessionmaker() as db:
        row = await db.get(EmployeeTask, broken.id)
        row.input_json = "not a sealed value"
        await db.commit()
    real = jobs.start_job

    async def flaky(app_, **kw):
        if "start_job breaks" in kw["messages"][0]["content"]:
            raise LookupError("no such thread")
        return await real(app_, **kw)

    monkeypatch.setattr(jobs, "start_job", flaky)
    await _set_employee_status(app, employee, "active")
    await ot.drain(app, fine.created_at)
    for task in (broken, refused):
        failed = await _task(app, task.id)
        assert failed.status == "failed" and failed.thread_id is None
        assert (await ot.view(app, failed))["error"] == "This task couldn't be started."
    assert (await _until(app, fine.id, "succeeded")).status == "succeeded"


async def test_the_callers_limits_only_lower_the_employees(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    Script(app, [FINAL], [FINAL])
    base = routine_limits(None, app.state.settings)
    higher = await _create(
        app, employee, key, limits={"max_steps": 9999, "max_usd": 500, "max_minutes": 9999}
    )
    lower = await _create(
        app, employee, key, limits={"max_steps": 5, "max_usd": 0.5, "max_minutes": 2}
    )
    high_job = await _job(app, higher.job_id)
    low_job = await _job(app, lower.job_id)
    assert (high_job.max_steps, high_job.max_usd, high_job.max_seconds) == (
        base.max_steps,
        base.max_usd,
        base.max_seconds,
    )
    assert (low_job.max_steps, low_job.max_usd, low_job.max_seconds) == (5, Decimal("0.5"), 120)
    for task in (higher, lower):
        await _until(app, task.id, "succeeded")


async def test_events_are_numbered_in_order(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    Script(app, [PLAN], [FINAL])
    task = await _create(app, employee, key)
    done = await _until(app, task.id, "succeeded")
    expected = [
        (1, "status", "queued"),
        (2, "status", "running"),
        (3, "tool_call", "share_plan"),
        (4, "tool_call", "final_answer"),
        (5, "status", "succeeded"),
    ]

    def shape(events):
        return [(s, k, b.get("status") or b.get("name")) for s, k, b in events]

    events = await _events(app, task.id)
    assert shape(events) == expected
    assert all(set(b) <= {"name", "seq"} for _, k, b in events if k == "tool_call")
    assert all("spent_usd" in b for _, k, b in events if k == "status")
    # Replays (a step run again after a restart) add nothing.
    await ot.on_job_event(done.job_id, {"kind": "tool_call", "name": "share_plan", "seq": 1})
    await ot.on_job_event(done.job_id, {"kind": "status", "status": "running"})
    await ot.on_job_event(done.job_id, {"kind": "status", "status": "done"})
    assert shape(await _events(app, task.id)) == expected


async def test_drain_records_an_end_the_observer_missed(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    Script(app, [FINAL])
    task = await _create(app, employee, key, webhook_url=HOOK)
    done = await _until(app, task.id, "succeeded")
    async with app.state.sessionmaker() as db:  # as if the end event never arrived
        row = await db.get(EmployeeTask, done.id)
        row.status, row.ended_at, row.result_json = "running", None, None
        await db.execute(
            delete(EmployeeTaskEvent).where(
                EmployeeTaskEvent.task_id == done.id, EmployeeTaskEvent.seq == 4
            )
        )
        await db.execute(delete(WebhookDelivery).where(WebhookDelivery.task_id == done.id))
        await db.commit()
    await ot.drain(app, done.created_at)
    again = await _task(app, done.id)
    assert again.status == "succeeded"
    assert (await ot.view(app, again))["result"] == {"text": "Done.", "data": None}
    assert [k for _, k, _ in await _events(app, done.id)][-1] == "status"
    assert len(await _events(app, done.id)) == 4
    assert await _deliveries(app, done.id) == ["ended"]


async def test_a_stale_waiting_event_never_moves_a_running_task_back(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    opened = gate(app, [FINAL])
    task = await _create(app, employee, key)
    assert (await _job(app, task.job_id)).status == "running"
    before = await _events(app, task.id)
    await ot.on_job_event(task.job_id, {"kind": "status", "status": "waiting"})
    assert (await _task(app, task.id)).status == "running"
    assert await _events(app, task.id) == before
    opened.set()
    await _until(app, task.id, "succeeded")


async def test_cancelling_a_task_waiting_on_an_approval_expires_the_approval(krunning):
    from zerolag.connections.models import Approval

    app = krunning
    employee, key = await _outside(app, KB_PLAN)
    Script(app, [PLAN], [_write()], [FINAL])
    task = await _create(app, employee, key, "Save the Acme note.", webhook_url=HOOK)
    waiting = await _until(app, task.id, "waiting")
    approval, _item = await _card(app, waiting.thread_id)
    asked = await ot.cancel(app, waiting)
    assert asked.cancel_requested and asked.status == "waiting"
    done = await _until(app, task.id, *ot.ENDED)
    assert done.status == "cancelled"
    async with app.state.sessionmaker() as db:
        assert (await db.get(Approval, approval.id)).status == "expired"
    view = await ot.view(app, done)
    assert view["approvals"] == [{"title": 'Save "Acme" to Clients', "decision": "timed_out"}]
    assert await _deliveries(app, task.id) == ["waiting", "ended"]


# --- revoked keys and outside access turned off -----------------------------------------------


async def _queue_two_behind_two_busy(app, employee, key, other_key=None):
    """Two running tasks hold both slots; returns (busy, queued with `key`, queued with
    `other_key` or None)."""
    busy = [await _create(app, employee, key, f"busy {i}", webhook_url=HOOK) for i in range(2)]
    mine = await _create(app, employee, key, "queued on this key", webhook_url=HOOK)
    other = None
    if other_key is not None:
        other = await _create(app, employee, other_key, "queued on another key", webhook_url=HOOK)
    assert mine.status == "queued"
    return busy, mine, other


async def _cancelled_quietly(app, task_id: str, sentence: str) -> None:
    task = await _task(app, task_id)
    assert task.status == "cancelled" and task.ended_at is not None
    assert task.thread_id is None and task.job_id is None  # it never started
    view = await ot.view(app, task)
    assert view["error"] == sentence and view["result"] is None
    assert [(k, b["status"]) for _, k, b in await _events(app, task_id)] == [
        ("status", "queued"),
        ("status", "cancelled"),
    ]
    assert await _deliveries(app, task_id) == []  # no webhook: the caller's key is gone


async def test_revoking_a_key_cancels_its_queued_tasks_and_drain_never_starts_them(
    running_app, outside_employee
):
    app = running_app
    employee, key = outside_employee
    async with app.state.sessionmaker() as db:
        other, _ = await keys.create_key(db, employee.owner_id, employee.project_id, "Other")
        await db.commit()
    opened = gate(app, [FINAL])
    busy, mine, kept = await _queue_two_behind_two_busy(app, employee, key, other)
    async with app.state.sessionmaker() as db:
        await keys.revoke_key(
            db, employee.owner_id, employee.project_id, key.id, app.state.settings
        )
        await db.commit()
    await _cancelled_quietly(app, mine.id, ot.KEY_REVOKED)
    assert ot.KEY_REVOKED == "This task was cancelled because its key was revoked."
    assert (await _task(app, kept.id)).status == "queued"  # another key's task waits on
    assert [(await _task(app, t.id)).status for t in busy] == ["running", "running"]
    opened.set()  # running tasks carry on
    for task in busy:
        await _until(app, task.id, "succeeded")
    await ot.drain(app, mine.created_at)
    assert (await _until(app, kept.id, "succeeded")).status == "succeeded"
    await _cancelled_quietly(app, mine.id, ot.KEY_REVOKED)


async def test_turning_outside_access_off_cancels_every_queued_task(running_app, outside_employee):
    app = running_app
    employee, key = outside_employee
    opened = gate(app, [FINAL])
    busy, mine, _ = await _queue_two_behind_two_busy(app, employee, key)
    async with app.state.sessionmaker() as db:
        await keys.disable(db, employee.owner_id, employee.project_id, app.state.settings)
        await db.commit()
    await _cancelled_quietly(app, mine.id, ot.ACCESS_OFF)
    assert ot.ACCESS_OFF == "This task was cancelled because outside access was turned off."
    opened.set()
    for task in busy:  # running tasks carry on
        await _until(app, task.id, "succeeded")
    await ot.drain(app, mine.created_at)
    await _cancelled_quietly(app, mine.id, ot.ACCESS_OFF)


@pytest.mark.parametrize("how", ["revoked", "off"])
async def test_drain_cancels_a_queued_task_whose_key_or_access_is_gone(
    running_app, outside_employee, how
):
    """As if the revoke raced the queue: the task is still queued when its start comes."""
    app = running_app
    employee, key = outside_employee
    Script(app, [FINAL])
    await _set_employee_status(app, employee, "paused")
    task = await _create(app, employee, key, webhook_url=HOOK)
    assert task.status == "queued"
    async with app.state.sessionmaker() as db:
        row = await keys.owned_employee(db, employee.owner_id, employee.project_id)
        row.status = "active"
        if how == "off":
            row.outside_enabled = False
        else:
            k = await db.get(type(key), key.id)
            k.revoked_at = task.created_at
        await db.commit()
    await ot.drain(app, task.created_at)
    await _cancelled_quietly(app, task.id, ot.KEY_REVOKED if how == "revoked" else ot.ACCESS_OFF)


async def test_drain_never_expires_a_task_whose_job_was_made(running_app, outside_employee):
    """A task still `queued` whose job exists (its start was cut off before the task was
    updated) is followed to its job's end, not expired."""
    app = running_app
    employee, key = outside_employee
    Script(app, [FINAL])
    task = await _create(app, employee, key)
    done = await _until(app, task.id, "succeeded")
    await _until_job_done(app, done.job_id)
    async with app.state.sessionmaker() as db:  # as if the start never recorded its job
        row = await db.get(EmployeeTask, done.id)
        row.status, row.ended_at, row.result_json, row.started_at = "queued", None, None, None
        await db.commit()
    await ot.drain(app, done.created_at + timedelta(hours=25))
    again = await _task(app, done.id)
    assert again.status == "succeeded"
    assert (await ot.view(app, again))["result"] == {"text": "Done.", "data": None}


async def _until_job_done(app, job_id: str) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + 15
    while (await _job(app, job_id)).status not in ("done", "error", "stopped"):
        assert loop.time() < end
        await asyncio.sleep(0.05)
