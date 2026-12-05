"""AI employees' routines: the scheduler tick, schedules and new-mail polling.

`tick(app, now)` runs every minute (a DBOS scheduled workflow, registered with the job
runtime; tests call it directly with a frozen clock). It:
- prunes the people scan's checkpoints older than 7 days;
- finds the due routines of active employees (`next_run_at` at or before now; null means
  "not scheduled yet": a schedule computes its next time, a new-mail routine checks now);
- claims each one atomically: the row is locked (`FOR UPDATE SKIP LOCKED`) only while its
  `next_run_at` is still the value the tick saw, so two ticks never both start a run. The
  lock is held until the run has started (or was skipped), then the new `next_run_at` is
  committed with it; a concurrency refusal rolls the claim back, so it stays due for the
  next tick;
- computes the next time from `now`, never from the missed time: downtime across a due
  time gives one catch-up run.

A routine never runs twice at once: a due time while its previous run is still active is
skipped ("Skipped: the previous run was still going.").

New-mail routines poll Gmail (`GMAIL_FETCH_EMAILS`, `after:` the cursor) as the employee's
own identity through the tool gateway, every `employee_poll_seconds`. The cursor is the
latest mail time handed to a run (whole seconds) plus the ids seen at that second. The
first poll only sets the cursor to now. A run gets at most 100 ids, oldest first; the
cursor moves only after that run has started, so a skipped or refused run never moves it
and no mail is passed over. A failed poll backs off (5, 15, 60 minutes, then hourly) and
says why in a plain sentence; reconnecting Gmail makes it check again at once.

Each run is an `employee` job on the routine's own thread, opened by "Routine: <name>".
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import AgentIdentity
from zerolag.assistant.models import ACTIVE, AssistantJob, AssistantMessage, AssistantThread
from zerolag.connections import tools as app_tools
from zerolag.connections.service import connection_for
from zerolag.employees.identity import routine_title
from zerolag.employees.models import Employee, EmployeeRoutine, EmployeeScanPage
from zerolag.employees.spec import KIND, routine_limits, routine_messages
from zerolag.employees.tools import FETCH_EMAILS, GMAIL, _when
from zerolag.proxy.tokens import ModelToken, issue_token

log = logging.getLogger(__name__)

TICK = "employees.tick"
EVERY_MINUTE = "* * * * *"

MAX_IDS = 100  # emails handed to one run
FETCH_PAGE = 500  # Gmail's largest page
MAX_FETCH_PAGES = 10  # per window; a bigger backlog is fetched in narrower time windows
MAX_WINDOWS = 6
BACKOFF_S = (5 * 60, 15 * 60, 60 * 60)  # then hourly
SCAN_KEEP = timedelta(days=7)
POLL_TOKEN_LIFETIME = timedelta(hours=1)
POLL_TOKEN_REUSE = timedelta(minutes=50)

SKIPPED = "Skipped: the previous run was still going."
STARTED = "Started a run."
FIRST_POLL = "Watching for new mail from now on."
NO_MAIL = "No new mail."
GMAIL_NOT_CONNECTED = "Gmail isn't connected. Reconnect it in Connections."
GMAIL_NOT_ALLOWED = "This AI employee can't use Gmail. Add Gmail to its plan."
GMAIL_FAILED = "Gmail couldn't be checked, so Zerolag will try again later."
TOO_MUCH_MAIL = "There's too much new mail to sort through at once."
WAITING_RUNNING = "Waiting to start: you already have 3 jobs running."
WAITING_ANSWERS = "Waiting to start: 20 jobs are waiting for your answer."
RUN_BUSY = "The previous run is still going. Wait for it to finish or stop it."
RUN_STARTING = "This routine is starting already."
ROUTINE_FAILED = "This routine couldn't run."

# Refusals that leave the routine due, so the next tick tries again.
_RETRY = {jobs.TOO_MANY_JOBS: WAITING_RUNNING, jobs.TOO_MANY_WAITING: WAITING_ANSWERS}
_CONNECTION = {
    "That app isn't connected.",
    "That app needs reconnecting.",
    "Finish connecting that app.",
}
_NOT_ALLOWED = "This agent isn't allowed to use that app."


def started(count: int | None = None) -> str:
    if not count:
        return STARTED
    return f"Started a run for {count} new email{'s' if count != 1 else ''}."


class RoutineBusy(Exception):
    """Run now while the previous run is still going (or the tick is starting it)."""


# --- schedules --------------------------------------------------------------------------------


def next_due(cron: str, timezone: str, now: datetime) -> datetime:
    """The schedule's first time after `now`, in its own time zone, as UTC."""
    local = now.astimezone(ZoneInfo(timezone))
    return croniter(cron, local).get_next(datetime).astimezone(UTC)


def _next_at(routine: EmployeeRoutine, now: datetime, poll_s: int) -> datetime:
    if routine.kind == "schedule" and routine.cron:
        return next_due(routine.cron, routine.timezone or "UTC", now)
    return now + timedelta(seconds=poll_s)


def _backoff(failures: int) -> timedelta:
    return timedelta(seconds=BACKOFF_S[min(failures, len(BACKOFF_S)) - 1])


# --- the tick ---------------------------------------------------------------------------------


async def tick(app: Any, now: datetime) -> None:
    """One minute's work: prune old checkpoints, then fire every due routine once."""
    sm = app.state.sessionmaker
    async with sm() as db:
        await db.execute(
            delete(EmployeeScanPage).where(EmployeeScanPage.created_at < now - SCAN_KEEP)
        )
        await db.commit()
    for routine_id, seen in await _due(app, now):
        try:
            await _claim_and_fire(app, routine_id, seen, now)
        except Exception:
            log.exception("a routine couldn't be run")


async def _due(app: Any, now: datetime) -> list[tuple[str, datetime | None]]:
    """(routine id, its next_run_at as seen) for each routine to fire now: due ones, and
    new-mail routines backing off whose Gmail has been reconnected since it failed."""
    async with app.state.sessionmaker() as db:
        base = (
            select(EmployeeRoutine.id, EmployeeRoutine.next_run_at)
            .join(Employee, Employee.id == EmployeeRoutine.employee_id)
            .where(Employee.status == "active", EmployeeRoutine.enabled.is_(True))
        )
        due = list(
            (
                await db.execute(
                    base.where(
                        (EmployeeRoutine.next_run_at.is_(None))
                        | (EmployeeRoutine.next_run_at <= now)
                    ).order_by(EmployeeRoutine.next_run_at.asc().nulls_first())
                )
            ).all()
        )
        waiting = (
            await db.execute(
                select(EmployeeRoutine, Employee.owner_id)
                .join(Employee, Employee.id == EmployeeRoutine.employee_id)
                .where(
                    Employee.status == "active",
                    EmployeeRoutine.enabled.is_(True),
                    EmployeeRoutine.kind == "new_mail",
                    EmployeeRoutine.next_run_at > now,
                )
            )
        ).all()
        for routine, owner_id in waiting:
            cursor = routine.cursor_json or {}
            if not cursor.get("failures"):
                continue
            if await _reconnected(db, owner_id, cursor.get("failed_at")):
                due.append((routine.id, routine.next_run_at))
    return [(r[0], r[1]) for r in due]


async def _reconnected(db: AsyncSession, owner_id: str, failed_at: Any) -> bool:
    conn = await connection_for(db, owner_id, GMAIL)
    if conn is None or conn.status != "active" or not isinstance(failed_at, str):
        return False
    try:
        failed = datetime.fromisoformat(failed_at)
    except ValueError:
        return True
    changed = max(conn.created_at, conn.updated_at or conn.created_at)
    return changed > failed


async def _claim_and_fire(app: Any, routine_id: str, seen: datetime | None, now: datetime) -> None:
    async with app.state.sessionmaker() as db:
        # The claim: locked only while next_run_at is still what this tick saw. Another
        # tick holding it (or that already moved it) means this one leaves it alone.
        unchanged = (
            EmployeeRoutine.next_run_at.is_(None)
            if seen is None
            else EmployeeRoutine.next_run_at == seen
        )
        routine = await db.scalar(
            select(EmployeeRoutine)
            .where(EmployeeRoutine.id == routine_id, unchanged)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if routine is None or not routine.enabled:
            return
        employee = await db.get(Employee, routine.employee_id)
        if employee is None or employee.status != "active":
            return
        if routine.kind == "schedule" and seen is None:
            # Not scheduled yet (new, rescheduled, resumed): its first time from now.
            routine.next_run_at = _next_at(routine, now, _poll_s(app))
            await db.commit()
            return
        if routine.kind == "schedule" and await _ran_since(db, routine, seen):
            # A run for this due time started already (the process stopped before the
            # claim was saved): never a second one.
            routine.next_run_at = _next_at(routine, now, _poll_s(app))
            await db.commit()
            return
        await fire(app, db, routine, employee, now)


def _poll_s(app: Any) -> int:
    return int(app.state.settings.employee_poll_seconds)


async def _thread_id(db: AsyncSession, routine: EmployeeRoutine) -> str | None:
    return await db.scalar(
        select(AssistantThread.id).where(AssistantThread.routine_id == routine.id)
    )


async def _active_job(db: AsyncSession, thread_id: str) -> str | None:
    return await db.scalar(
        select(AssistantJob.id)
        .where(AssistantJob.thread_id == thread_id, AssistantJob.status.in_(ACTIVE))
        .limit(1)
    )


async def _ran_since(db: AsyncSession, routine: EmployeeRoutine, due: datetime | None) -> bool:
    if due is None:
        return False
    thread_id = await _thread_id(db, routine)
    if thread_id is None:
        return False
    return (
        await db.scalar(
            select(AssistantJob.id)
            .where(AssistantJob.thread_id == thread_id, AssistantJob.created_at >= due)
            .limit(1)
        )
    ) is not None


# --- firing one routine -----------------------------------------------------------------------


async def fire(
    app: Any,
    db: AsyncSession,
    routine: EmployeeRoutine,
    employee: Employee,
    now: datetime,
    *,
    manual: bool = False,
) -> tuple[str | None, str]:
    """Run `routine` now: `routine` is locked in `db`'s open transaction, which this commits
    (or rolls back on a concurrency refusal, leaving the routine due). Returns (the job id
    or None, the outcome sentence). `manual` (Run now): a schedule keeps its next time, an
    active previous run raises RoutineBusy, and a refusal is raised as JobRefused."""
    poll_s = _poll_s(app)
    next_at = routine.next_run_at if manual and routine.kind == "schedule" else None
    next_at = next_at or _next_at(routine, now, poll_s)
    routine_id = routine.id

    async def settle(outcome: str, when: datetime | None = next_at, **values: Any) -> None:
        routine.next_run_at = when
        routine.last_outcome = outcome
        for key, value in values.items():
            setattr(routine, key, value)
        await db.commit()

    thread_id = await _thread_id(db, routine)
    if thread_id is None:  # activation always makes one; never run without it
        await settle(ROUTINE_FAILED)
        return None, ROUTINE_FAILED
    if await _active_job(db, thread_id):
        if manual:
            await db.rollback()
            raise RoutineBusy(RUN_BUSY)
        await settle(SKIPPED)
        return None, SKIPPED

    trigger: dict | None = None
    cursor_after: dict | None = None
    count: int | None = None
    if routine.kind == "new_mail":
        cursor = routine.cursor_json or {}
        if "after" not in cursor:
            # The first poll: old mail is left alone (a backfill is its own routine).
            await settle(FIRST_POLL, cursor_json={"after": int(now.timestamp()), "seen": []})
            return None, FIRST_POLL
        items, error = await _new_mail(app, employee, cursor, now)
        if error is not None:
            failures = int(cursor.get("failures") or 0) + 1
            await settle(
                error,
                now + _backoff(failures),
                cursor_json={
                    **cursor,
                    "failures": failures,
                    "failed_at": datetime.now(UTC).isoformat(),
                },
            )
            return None, error
        clean = {"after": int(cursor["after"]), "seen": list(cursor.get("seen") or [])}
        if not items:
            await settle(NO_MAIL, cursor_json=clean)
            return None, NO_MAIL
        batch, more = items[:MAX_IDS], len(items) > MAX_IDS
        last = batch[-1][0]
        seen = {mid for sec, mid in batch if sec == last}
        if last == clean["after"]:
            seen |= set(clean["seen"])
        cursor_after = {"after": last, "seen": sorted(seen)}
        count = len(batch)
        trigger = {"new_email_ids": [mid for _sec, mid in batch], "more_waiting": more}

    try:
        job_id = await _start(app, routine, employee, thread_id, trigger)
    except jobs.JobRefused as exc:
        sentence = str(exc)
        await db.rollback()  # the claim too: still due
        if sentence in _RETRY:
            await _note(app, routine_id, _RETRY[sentence])
            if manual:
                raise
            return None, _RETRY[sentence]
        if sentence == jobs.THREAD_BUSY:
            if manual:
                raise RoutineBusy(RUN_BUSY) from exc
            await _note(app, routine_id, SKIPPED, next_at)
            return None, SKIPPED
        await _note(app, routine_id, sentence, next_at)
        if manual:
            raise
        return None, sentence
    values: dict[str, Any] = {"last_job_id": job_id, "last_run_at": now}
    if cursor_after is not None:
        values["cursor_json"] = cursor_after  # only now that the run has started
    outcome = started(count)
    await settle(outcome, **values)
    return job_id, outcome


async def _note(app: Any, routine_id: str, outcome: str, next_at: datetime | None = None) -> None:
    values: dict[str, Any] = {"last_outcome": outcome}
    if next_at is not None:
        values["next_run_at"] = next_at
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(EmployeeRoutine).where(EmployeeRoutine.id == routine_id).values(**values)
        )
        await db.commit()


async def _start(
    app: Any,
    routine: EmployeeRoutine,
    employee: Employee,
    thread_id: str,
    trigger: dict | None,
) -> str:
    """Open the run on the routine's thread ("Routine: <name>") and start its job. The
    opening message is removed again if the job is refused."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        message_id = await jobs.post_message(
            db, settings, thread_id, "text", {"text": routine_title(routine.name)}
        )
        await db.commit()
    try:
        return await jobs.start_job(
            app,
            owner_id=employee.owner_id,
            thread_id=thread_id,
            kind=KIND,
            messages=routine_messages(routine.name, routine.instructions, trigger),
            limits=routine_limits(routine.limits_json, settings),
            one_per_thread=True,
            agent_id=employee.project_id,
        )
    except BaseException:
        async with app.state.sessionmaker() as db:
            await db.execute(delete(AssistantMessage).where(AssistantMessage.id == message_id))
            await db.commit()
        raise


# --- polling Gmail ----------------------------------------------------------------------------

# The poll's own token per employee: (plaintext, token id, reuse until).
_POLL_TOKENS: dict[str, tuple[str, str, datetime]] = {}


async def _poll_identity(app: Any, employee: Employee) -> AgentIdentity:
    """The employee's identity with a short-lived `employee` token for `app_run` only,
    reused for 50 minutes, then replaced (the old one revoked)."""
    identity = AgentIdentity(employee.owner_id, employee.project_id)
    held = _POLL_TOKENS.get(employee.project_id)
    real_now = datetime.now(UTC)
    if held is not None and held[2] > real_now:
        return identity.with_token(held[0])
    async with app.state.sessionmaker() as db:
        plaintext, row = await issue_token(
            db,
            employee.owner_id,
            "employee",
            "Employee mail check",
            agent_id=employee.project_id,
            tools=[app_tools.APP_RUN],
            long_running=True,  # as the employee's job tokens: one flag per agent
            expires_at=real_now + POLL_TOKEN_LIFETIME,
        )
        if held is not None:
            await db.execute(
                update(ModelToken)
                .where(ModelToken.id == held[1], ModelToken.revoked_at.is_(None))
                .values(revoked_at=real_now)
            )
        await db.commit()
        _POLL_TOKENS[employee.project_id] = (plaintext, row.id, real_now + POLL_TOKEN_REUSE)
    return identity.with_token(plaintext)


def _plain(error: Any) -> str:
    if error in _CONNECTION:
        return GMAIL_NOT_CONNECTED
    if error == _NOT_ALLOWED:
        return GMAIL_NOT_ALLOWED
    return GMAIL_FAILED


async def _fetch(app: Any, employee: Employee, args: dict) -> tuple[dict | None, str | None]:
    """One GMAIL_FETCH_EMAILS through the tool gateway as the employee (one app call in its
    usage): (the page, None) or (None, the plain sentence)."""
    from zerolag.tools.routes import UNAUTHORISED

    data = {"app": GMAIL, "action": FETCH_EMAILS, "args": args}
    body: Any = None
    for _attempt in range(2):
        identity = await _poll_identity(app, employee)
        try:
            with app_tools.uncapped():  # read here, never shown to a model: not cut
                body = await jobs.call_tool(app, identity, app_tools.APP_RUN, data)
        except Exception as exc:  # noqa: BLE001
            log.error("mail check failed: %s", type(exc).__name__)
            return None, GMAIL_FAILED
        if isinstance(body, dict) and body.get("error") == UNAUTHORISED:
            _POLL_TOKENS.pop(employee.project_id, None)  # revoked or gone: a new one
            continue
        break
    if not isinstance(body, dict) or not body.get("ok"):
        return None, _plain(body.get("error") if isinstance(body, dict) else None)
    inner = body.get("result") if isinstance(body.get("result"), dict) else {}
    if not inner.get("ok"):
        return None, _plain(inner.get("error"))
    page = inner.get("result")
    return (page if isinstance(page, dict) else {}), None


async def _new_mail(
    app: Any, employee: Employee, cursor: dict, now: datetime
) -> tuple[list[tuple[int, str]], str | None]:
    """Every email after the cursor, oldest first, as (second, id). A backlog too big for
    one window is fetched again in a narrower time window starting at the cursor, so the
    oldest mail is always the one handed on."""
    after = int(cursor["after"])
    seen = {str(x) for x in cursor.get("seen") or []}
    upper: int | None = None
    for _ in range(MAX_WINDOWS):
        # One second early: the boundary second's other emails (`seen` filters the rest).
        query = f"after:{after - 1}" + (f" before:{upper}" if upper is not None else "")
        found: dict[str, int] = {}
        token: str | None = None
        complete = False
        for _page in range(MAX_FETCH_PAGES):
            args: dict[str, Any] = {"query": query, "max_results": FETCH_PAGE, "verbose": False}
            if token:
                args["page_token"] = token
            page, error = await _fetch(app, employee, args)
            if error is not None:
                return [], error
            assert page is not None
            for message in page.get("messages") or []:
                if not isinstance(message, dict):
                    continue
                mid = message.get("messageId") or message.get("id")
                ts = _when(message)
                if not isinstance(mid, str) or not mid or ts is None:
                    continue
                sec = int(ts)
                if sec < after or (sec == after and mid in seen):
                    continue
                found[mid] = sec
            token = (
                page.get("nextPageToken") if isinstance(page.get("nextPageToken"), str) else None
            )
            if not token:
                complete = True
                break
        if complete:
            return sorted((sec, mid) for mid, sec in found.items()), None
        top = upper if upper is not None else int(now.timestamp()) + 1
        if top - after <= 1:
            break
        upper = after + max(1, (top - after) // 2)
    return [], TOO_MUCH_MAIL


jobs.register_tick(TICK, EVERY_MINUTE, tick)
