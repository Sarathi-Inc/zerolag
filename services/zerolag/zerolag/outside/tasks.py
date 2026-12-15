"""Outside tasks: create, queue, start, follow, cancel and expire them.

A task from outside Zerolag is an ordinary `employee` job (`start_job(outside=True)`) on its
own outside thread, opened by "From outside: <first 6 words>". When no outside slot is free
it waits `queued`: a per-employee FIFO of up to MAX_QUEUED tasks, started oldest first by
`drain` (the minute tick `outside.drain`, and right after any outside job ends). A task queued
for QUEUE_HOURS without starting ends `expired`. Revoking a key ends that key's queued tasks
`cancelled`, and turning outside access off ends all of its key tasks (`cancel_queued`, no
webhook: the caller's key is gone); revoking a personal token ends its queued tasks the same
way. A task found that way when it would start is ended the same way. Tasks already running
carry on.

The task follows its job through the runtime's observer. Observer events can come twice (a
step run again after a restart) and a `running` one can be missed after a crash, so the job
row is the truth: each event syncs the task to its job's status, a status event is appended
only when the task's status changes, and a tool_call event only once per step. `drain` also
reconciles every open task with its job, so a missed end is still recorded.

Events (`EmployeeTaskEvent`, numbered from 1 per task): `status` with `{"status",
"spent_usd"}` (the spend so far rides on each status event: there are no separate `cost`
events), and `tool_call` with `{"name", "seq"}` (the tool's name and step number only, never
its input or output).

A task's result is stored sealed as `{"result": {"text", "data"} | None, "error": str | None}`.
"""

import logging
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import (
    ACTIVE,
    AssistantJob,
    AssistantMessage,
    AssistantStep,
    AssistantThread,
)
from zerolag.connections.models import Approval
from zerolag.employees.models import Employee
from zerolag.employees.spec import KIND, outside_messages, routine_limits
from zerolag.ids import new_id
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import (
    EmployeeKey,
    EmployeeTask,
    EmployeeTaskEvent,
    WebhookDelivery,
)

log = logging.getLogger(__name__)

TICK = "outside.drain"
EVERY_MINUTE = "* * * * *"
MAX_QUEUED = 50
QUEUE_HOURS = 24
RETRY_AFTER_S = 60
TITLE_WORDS = 6
KEY_NAME_MAX = 60

QUEUE_FULL = "This AI employee has too many tasks waiting. Try again later."
EXPIRED = "This task waited 24 hours without starting."
KEY_REVOKED = "This task was cancelled because its key was revoked."
TOKEN_REVOKED = "This task was cancelled because its token was revoked."
ACCESS_OFF = "This task was cancelled because outside access was turned off."
NOT_STARTED = "This task couldn't be started."

OPEN = ("queued", "running", "waiting")
ENDED = ("succeeded", "failed", "cancelled", "stopped", "expired")
# Refusals that mean "not now": the task stays queued (a paused employee's too, until it is
# resumed or the task expires).
CAPACITY = (
    jobs.OUTSIDE_BUSY,
    jobs.OUTSIDE_WAITING_FULL,
    jobs.TOO_MANY_JOBS,
    jobs.EMPLOYEE_PAUSED,
)
LIMITS = (jobs.STEP_LIMIT, jobs.SPEND_LIMIT, jobs.TIME_LIMIT)
DECISIONS = {
    "pending": "pending",
    "approved": "approved",
    "partly_approved": "approved",
    "done": "approved",
    "rejected": "declined",
    "expired": "timed_out",
}


def _now() -> datetime:
    return datetime.now(UTC)


def _one_line(text: str) -> str:
    """No control characters or line breaks, no `<`, `>` or `"`, single spaces."""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in text
        if ch.isspace() or not unicodedata.category(ch).startswith("C")
    )
    kept = re.sub(r'[<>"]', "", kept)
    return " ".join(kept.split())


def key_label(name: str) -> str:
    """A key's name as it may appear in the employee's prompt: one short plain line."""
    return _one_line(name)[:KEY_NAME_MAX].strip()


def title_for(input: str) -> str:
    return "From outside: " + " ".join(_one_line(input).split()[:TITLE_WORDS])


def task_limits(limits: dict | None, settings: Any) -> dict:
    """The employee's routine limits, lowered (never raised) by the caller's `limits`
    (`max_steps`, `max_usd`, `max_minutes`). Stored on the task as plain JSON."""
    base = routine_limits(None, settings)
    steps, usd, minutes = base.max_steps, base.max_usd, base.max_seconds // 60
    given = limits or {}
    if given.get("max_steps") is not None:
        steps = max(1, min(steps, int(given["max_steps"])))
    if given.get("max_usd") is not None:
        usd = max(Decimal(0), min(usd, Decimal(str(given["max_usd"]))))
    if given.get("max_minutes") is not None:
        minutes = max(1, min(minutes, int(given["max_minutes"])))
    return {"max_steps": steps, "max_usd": str(usd), "max_minutes": minutes}


def _job_limits(limits_json: dict) -> jobs.Limits:
    return jobs.Limits(
        max_steps=int(limits_json["max_steps"]),
        max_usd=Decimal(str(limits_json["max_usd"])),
        max_seconds=int(limits_json["max_minutes"]) * 60,
    )


# --- events -----------------------------------------------------------------------------------


async def _append(db: AsyncSession, task_id: str, kind: str, body: dict) -> None:
    """The task's next event. The caller holds the task's row lock."""
    last = await db.scalar(
        select(func.max(EmployeeTaskEvent.seq)).where(EmployeeTaskEvent.task_id == task_id)
    )
    db.add(EmployeeTaskEvent(task_id=task_id, seq=(last or 0) + 1, kind=kind, body_json=body))
    await db.flush()


def _spent(job: AssistantJob | None) -> float:
    return float(job.spent_usd) if job is not None else 0.0


async def _set_status(
    db: AsyncSession,
    task: EmployeeTask,
    status: str,
    job: AssistantJob | None,
    notify: bool = True,
) -> None:
    """Move the task to `status` (a no-op when it is there already), with its event and,
    for a webhook caller (unless `notify` is False), its delivery: once on the first wait,
    once at the end."""
    if task.status == status:
        return
    task.status = status
    if status in ("running", "waiting") and task.started_at is None:
        task.started_at = _now()
    if status in ENDED:
        task.ended_at = _now()
    await _append(db, task.id, "status", {"status": status, "spent_usd": _spent(job)})
    if task.webhook_url and notify:
        if status == "waiting" and not task.notified_waiting:
            task.notified_waiting = True
            db.add(WebhookDelivery(task_id=task.id, event="waiting"))
        elif status in ENDED:
            db.add(WebhookDelivery(task_id=task.id, event="ended"))


def _end_status(task: EmployeeTask, job: AssistantJob) -> str:
    if job.status == "done":
        return "succeeded"
    if job.status == "stopped":
        return "cancelled" if (job.stop_requested or task.cancel_requested) else "stopped"
    return "stopped" if job.error in LIMITS else "failed"


async def _job_result(db: AsyncSession, job: AssistantJob, settings: Any) -> dict | None:
    """The job's final `result` message, as `{text, data}`."""
    body = await db.scalar(
        select(AssistantMessage.body_json)
        .where(AssistantMessage.job_id == job.id, AssistantMessage.kind == "result")
        .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
        .limit(1)
    )
    if body is None:
        return None
    text = (jobs.unseal(body, settings) or {}).get("text")
    return {"text": text, "data": None} if isinstance(text, str) else None


async def _sync(db: AsyncSession, app: Any, task: EmployeeTask, job: AssistantJob) -> bool:
    """Bring a locked open task in line with its job. True: the task ended now."""
    if task.job_id is None:
        task.job_id = job.id
    if task.status not in OPEN:
        return False
    if job.status in ACTIVE:
        await _set_status(db, task, job.status, job)
        return False
    status = _end_status(task, job)
    result = await _job_result(db, job, app.state.settings)
    error = job.error if job.status == "error" else None
    task.result_json = jobs.seal({"result": result, "error": error}, app.state.settings)
    await _set_status(db, task, status, job)
    return True


# --- the observer ------------------------------------------------------------------------------


async def on_job_event(job_id: str, event: dict) -> None:
    """Told about each outside job's changes (after their commit). Quick writes only: the
    queue is drained in the background once a job ends."""
    app = jobs.current_app()
    if app is None:
        return
    async with app.state.sessionmaker() as db:
        found = (
            await db.execute(
                select(AssistantJob.thread_id, AssistantJob.outside).where(
                    AssistantJob.id == job_id
                )
            )
        ).first()
        if found is None or not found.outside:
            return
        task = await db.scalar(
            select(EmployeeTask).where(EmployeeTask.thread_id == found.thread_id).with_for_update()
        )
        if task is None:
            return
        # The job as it is now, read under the task's lock: an older event's view of it (a
        # `waiting` heard after the resume) never moves the task back.
        job = await db.scalar(
            select(AssistantJob)
            .where(AssistantJob.id == job_id)
            .execution_options(populate_existing=True)
        )
        if job is None:
            return
        if event.get("kind") == "tool_call" and task.status in OPEN:
            seq = int(event.get("seq") or 0)
            seen = await db.scalar(
                select(EmployeeTaskEvent.seq).where(
                    EmployeeTaskEvent.task_id == task.id,
                    EmployeeTaskEvent.kind == "tool_call",
                    EmployeeTaskEvent.body_json["seq"].as_integer() == seq,
                )
            )
            if seen is None:
                name = str(event.get("name") or "")[:200]
                await _append(db, task.id, "tool_call", {"name": name, "seq": seq})
        await _sync(db, app, task, job)
        await db.commit()
    if event.get("kind") == "status" and event.get("status") in ("done", "error", "stopped"):
        jobs.run_detached(drain(app, _now()))


jobs.register_observer(on_job_event)


# --- revoked keys and outside access turned off ------------------------------------------------


async def _end_cancelled(
    db: AsyncSession, task: EmployeeTask, sentence: str, settings: Any
) -> None:
    """End a locked queued task `cancelled` with `sentence`, sending no webhook."""
    task.result_json = jobs.seal({"result": None, "error": sentence}, settings)
    await _set_status(db, task, "cancelled", None, notify=False)


async def cancel_queued(
    db: AsyncSession,
    settings: Any,
    employee_id: str | None = None,
    key_id: str | None = None,
    *,
    token_id: str | None = None,
) -> None:
    """End queued tasks `cancelled`, in the caller's transaction: a revoked personal token's
    (`token_id`), a revoked key's (`key_id`), or, with only `employee_id`, every key task of
    an employee whose outside access was turned off (a personal token doesn't need that
    switch, so its tasks wait on)."""
    stmt = select(EmployeeTask).where(EmployeeTask.status == "queued")
    if token_id is not None:
        stmt = stmt.where(EmployeeTask.token_id == token_id)
        sentence = TOKEN_REVOKED
    elif key_id is not None:
        stmt = stmt.where(EmployeeTask.employee_id == employee_id, EmployeeTask.key_id == key_id)
        sentence = KEY_REVOKED
    else:
        if employee_id is None:
            raise ValueError("cancel_queued needs a token, a key or an employee")
        stmt = stmt.where(EmployeeTask.employee_id == employee_id, EmployeeTask.key_id.is_not(None))
        sentence = ACCESS_OFF
    for task in (await db.scalars(stmt.order_by(EmployeeTask.id).with_for_update())).all():
        await _end_cancelled(db, task, sentence, settings)


# --- creating and starting ---------------------------------------------------------------------


async def create_task(
    app: Any,
    employee: Employee,
    key: EmployeeKey,
    *,
    input: str,
    data: dict | None,
    limits: dict | None,
    webhook_url: str | None,
    idempotency_key: str | None,
) -> EmployeeTask:
    """A new task (committed `queued`, then started when a slot is free), or the key's task
    with the same `idempotency_key`. Raises OutsideRefused (429) when the queue is full."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        lock = f"outside_queue:{employee.id}"
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(lock))))
        if idempotency_key is not None:
            found = await _by_idempotency(db, key.id, idempotency_key)
            if found is not None:
                return found
        queued = await db.scalar(
            select(func.count())
            .select_from(EmployeeTask)
            .where(EmployeeTask.employee_id == employee.id, EmployeeTask.status == "queued")
        )
        if (queued or 0) >= MAX_QUEUED:
            raise OutsideRefused(429, QUEUE_FULL, retry_after=RETRY_AFTER_S)
        stmt = (
            insert(EmployeeTask)
            .values(
                id=new_id("etk"),
                employee_id=employee.id,
                owner_id=employee.owner_id,
                key_id=key.id,
                status="queued",
                input_json=jobs.seal({"input": input, "data": data}, settings),
                limits_json=task_limits(limits, settings),
                idempotency_key=idempotency_key,
                webhook_url=webhook_url,
                created_at=_now(),
            )
            .on_conflict_do_nothing(index_elements=["key_id", "idempotency_key"])
            .returning(EmployeeTask.id)
        )
        task_id = await db.scalar(stmt)
        if task_id is None:  # a concurrent retry made it first
            assert idempotency_key is not None
            found = await _by_idempotency(db, key.id, idempotency_key)
            assert found is not None
            await db.commit()
            return found
        await _append(db, task_id, "status", {"status": "queued", "spent_usd": 0.0})
        await db.commit()
    await _start_queued(app, employee.id)
    return await get(app, task_id)


async def _by_idempotency(db: AsyncSession, key_id: str, idem: str) -> EmployeeTask | None:
    return await db.scalar(
        select(EmployeeTask).where(
            EmployeeTask.key_id == key_id, EmployeeTask.idempotency_key == idem
        )
    )


async def get(app: Any, task_id: str) -> EmployeeTask:
    async with app.state.sessionmaker() as db:
        task = await db.get(EmployeeTask, task_id)
    assert task is not None
    return task


async def try_start(app: Any, task_id: str) -> bool:
    """Start a queued task's job now if a slot is free. True: it started."""
    return await _try_start(app, task_id) == "started"


async def _try_start(app: Any, task_id: str) -> str:
    """ "started", "queued" (no slot: it stays queued), or "skip" (not queued, or ended)."""
    if not jobs.running(app):
        return "queued"
    settings = app.state.settings
    sm = app.state.sessionmaker
    async with sm() as db:
        employee_id = await db.scalar(
            select(EmployeeTask.employee_id).where(EmployeeTask.id == task_id)
        )
    if employee_id is None:
        return "skip"
    # One start at a time per employee, held on its own connection for the whole start (the
    # observer writes the task while `start_job` runs, so no row lock is held across it).
    async with sm() as lock_db:
        lock = f"outside_start:{employee_id}"
        await lock_db.execute(select(func.pg_advisory_xact_lock(func.hashtext(lock))))
        async with sm() as db:
            task = await db.scalar(
                select(EmployeeTask).where(EmployeeTask.id == task_id).with_for_update()
            )
            if task is None or task.status != "queued":
                return "skip"
            if task.thread_id is not None:
                started = await db.scalar(
                    select(AssistantJob).where(AssistantJob.thread_id == task.thread_id)
                )
                if started is not None:  # it started before a crash: follow its job
                    await _sync(db, app, task, started)
                    await db.commit()
                    return "skip"
                # A start cut off before its job was made: open a fresh thread.
                await db.execute(
                    delete(AssistantThread).where(AssistantThread.id == task.thread_id)
                )
            employee = await db.get(Employee, task.employee_id)
            key = await db.get(EmployeeKey, task.key_id)
            gone = employee is not None and not employee.outside_enabled
            revoked = key is not None and key.revoked_at is not None
            if gone or revoked:  # waiting tasks never start once access or the key is gone
                await _end_cancelled(db, task, ACCESS_OFF if gone else KEY_REVOKED, settings)
                await db.commit()
                return "skip"
            if employee is None or employee.status != "active":
                return "queued"  # paused: it waits for the resume (or expires)
            try:
                if key is None:
                    raise LookupError("the task's key is gone")
                given = jobs.unseal(task.input_json, settings) or {}
                text = str(given.get("input") or "")
                title = title_for(text)
                thread = AssistantThread(
                    owner_id=task.owner_id, agent_id=employee.project_id, outside=True, title=title
                )
                db.add(thread)
                await db.flush()
                await jobs.post_message(db, settings, thread.id, "text", {"text": title})
                task.thread_id = thread.id
                thread_id, owner_id, agent_id = thread.id, task.owner_id, employee.project_id
                messages = outside_messages(text, given.get("data"), key_label(key.name))
                limits = _job_limits(task.limits_json)
                await db.commit()
            except Exception as exc:  # noqa: BLE001 - never block the queue behind it
                log.error("an outside task couldn't be prepared: %s", type(exc).__name__)
                await db.rollback()
                await _fail(app, task_id, NOT_STARTED)
                return "skip"
        try:
            job_id = await jobs.start_job(
                app,
                owner_id=owner_id,
                thread_id=thread_id,
                kind=KIND,
                messages=messages,
                limits=limits,
                agent_id=agent_id,
                outside=True,
            )
        except jobs.JobRefused as exc:
            sentence = str(exc)
            async with sm() as db:
                await db.execute(delete(AssistantThread).where(AssistantThread.id == thread_id))
                task = await db.scalar(
                    select(EmployeeTask).where(EmployeeTask.id == task_id).with_for_update()
                )
                ended = task is not None and task.status == "queued" and sentence not in CAPACITY
                if ended:
                    assert task is not None
                    task.result_json = jobs.seal({"result": None, "error": sentence}, settings)
                    await _set_status(db, task, "failed", None)
                await db.commit()
            return "skip" if ended else "queued"
        except Exception as exc:  # noqa: BLE001 - never block the queue behind it
            log.error("an outside task couldn't be started: %s", type(exc).__name__)
            async with sm() as db:
                if not await db.scalar(
                    select(AssistantJob.id).where(AssistantJob.thread_id == thread_id)
                ):
                    await db.execute(delete(AssistantThread).where(AssistantThread.id == thread_id))
                    await db.commit()
            await _fail(app, task_id, NOT_STARTED)  # unless its job already ended it
            return "skip"
        async with sm() as db:
            task = await db.scalar(
                select(EmployeeTask).where(EmployeeTask.id == task_id).with_for_update()
            )
            job = await db.get(AssistantJob, job_id)
            if task is not None and job is not None:
                if task.status not in OPEN:  # cancelled or expired while it was starting
                    await jobs.request_stop(db, owner_id, job_id)
                else:
                    await _sync(db, app, task, job)
            await db.commit()
        await lock_db.commit()
    return "started"


async def _fail(app: Any, task_id: str, sentence: str) -> None:
    """End a still-queued task `failed` with `sentence`."""
    async with app.state.sessionmaker() as db:
        task = await db.scalar(
            select(EmployeeTask).where(EmployeeTask.id == task_id).with_for_update()
        )
        if task is not None and task.status == "queued":
            task.result_json = jobs.seal({"result": None, "error": sentence}, app.state.settings)
            await _set_status(db, task, "failed", None)
        await db.commit()


async def _start_queued(app: Any, employee_id: str) -> None:
    """Start the employee's queued tasks, oldest first, until one finds no slot. A paused
    employee's tasks stay queued."""
    tried: set[str] = set()
    while True:
        async with app.state.sessionmaker() as db:
            status = await db.scalar(select(Employee.status).where(Employee.id == employee_id))
            if status != "active":
                return
            ids = list(
                (
                    await db.scalars(
                        select(EmployeeTask.id)
                        .where(
                            EmployeeTask.employee_id == employee_id,
                            EmployeeTask.status == "queued",
                            EmployeeTask.id.not_in(tried),
                        )
                        .order_by(EmployeeTask.created_at, EmployeeTask.id)
                        .limit(10)
                    )
                ).all()
            )
        if not ids:
            return
        for task_id in ids:
            tried.add(task_id)
            if await _try_start(app, task_id) == "queued":
                return


# --- the queue: expiry, reconciling, draining --------------------------------------------------


async def drain(app: Any, now: datetime) -> None:
    """Reconcile open tasks with their jobs, expire tasks queued over QUEUE_HOURS (never one
    whose job was made), then start queued tasks, oldest first per employee, until one finds
    no slot."""
    sm = app.state.sessionmaker
    async with sm() as db:
        pairs = (
            await db.execute(
                select(EmployeeTask.id, AssistantJob.id)
                .join(AssistantJob, AssistantJob.thread_id == EmployeeTask.thread_id)
                .where(EmployeeTask.status.in_(OPEN))
            )
        ).all()
    for task_id, job_id in pairs:
        try:
            async with sm() as db:
                task = await db.scalar(
                    select(EmployeeTask).where(EmployeeTask.id == task_id).with_for_update()
                )
                job = await db.get(AssistantJob, job_id)
                if task is not None and job is not None:
                    await _sync(db, app, task, job)
                await db.commit()
        except Exception:
            log.exception("could not reconcile an outside task")
    async with sm() as db:
        stale = (
            await db.scalars(
                select(EmployeeTask)
                .where(
                    EmployeeTask.status == "queued",
                    EmployeeTask.created_at <= now - timedelta(hours=QUEUE_HOURS),
                    # One whose job was made (a start in progress, or cut off) is followed
                    # instead: its job says how it ended.
                    ~exists().where(
                        AssistantJob.thread_id == EmployeeTask.thread_id,
                    ),
                )
                .with_for_update(skip_locked=True)
            )
        ).all()
        for task in stale:
            task.result_json = jobs.seal({"result": None, "error": EXPIRED}, app.state.settings)
            await _set_status(db, task, "expired", None)
        await db.commit()
    async with sm() as db:
        employees = (
            await db.execute(
                select(EmployeeTask.employee_id, func.min(EmployeeTask.created_at))
                .where(EmployeeTask.status == "queued")
                .group_by(EmployeeTask.employee_id)
                .order_by(func.min(EmployeeTask.created_at))
            )
        ).all()
    for employee_id, _ in employees:
        try:
            await _start_queued(app, employee_id)
        except Exception:
            log.exception("could not start queued outside tasks")


jobs.register_tick(TICK, EVERY_MINUTE, drain)


# --- cancelling and viewing --------------------------------------------------------------------


async def cancel(app: Any, task: EmployeeTask) -> EmployeeTask:
    """A queued task ends `cancelled` at once; a running or waiting one is asked to stop (it
    ends `cancelled` at its job's next step)."""
    async with app.state.sessionmaker() as db:
        row = await db.scalar(
            select(EmployeeTask).where(EmployeeTask.id == task.id).with_for_update()
        )
        if row is None:
            return task
        if row.status == "queued":
            row.result_json = jobs.seal({"result": None, "error": None}, app.state.settings)
            await _set_status(db, row, "cancelled", None)
        elif row.status in ("running", "waiting"):
            row.cancel_requested = True
            if row.job_id is not None:
                await jobs.request_stop(db, row.owner_id, row.job_id)
        await db.commit()
    return await get(app, task.id)


async def view(app: Any, task: EmployeeTask) -> dict:
    """`task_view` with the task's approvals, result and spend loaded."""
    settings = app.state.settings
    approvals: list[dict] = []
    spent = Decimal(0)
    async with app.state.sessionmaker() as db:
        if task.job_id is not None:
            spent = (
                await db.scalar(
                    select(AssistantJob.spent_usd).where(AssistantJob.id == task.job_id)
                )
            ) or Decimal(0)
            rows = (
                await db.execute(
                    select(Approval.id, Approval.summary, Approval.status)
                    .join(AssistantStep, AssistantStep.approval_id == Approval.id)
                    .where(AssistantStep.job_id == task.job_id)
                    .order_by(AssistantStep.seq)
                )
            ).all()
            seen: set[str] = set()
            for approval_id, summary, status in rows:
                if approval_id not in seen:
                    seen.add(approval_id)
                    approvals.append({"title": summary, "status": status})
    stored = jobs.unseal(task.result_json, settings) if task.result_json else None
    return task_view(task, approvals=approvals, result=stored, spent_usd=spent)


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


def task_view(
    task: EmployeeTask, *, approvals: list[dict], result: dict | None, spent_usd: Decimal
) -> dict:
    """What a caller sees of a task. `approvals`: `{title, status}` (an approval's status);
    `result`: the stored `{"result": {text, data} | None, "error"}`."""
    stored = result or {}
    return {
        "id": task.id,
        "status": task.status,
        "created_at": _iso(task.created_at),
        "started_at": _iso(task.started_at),
        "ended_at": _iso(task.ended_at),
        "result": stored.get("result"),
        "cost_usd": float(spent_usd),
        "approvals": [
            {"title": a["title"], "decision": DECISIONS.get(a["status"], "pending")}
            for a in approvals
        ],
        "waiting_for": "approval" if task.status == "waiting" else None,
        "error": stored.get("error"),
    }
