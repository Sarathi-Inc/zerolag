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
latest mail time handed to a run (whole seconds) plus the ids handed within a 10-minute
look-back window: each check reaches back that far, because Gmail's search can show an
email a little after its time, and leaves out the handed ids. The first poll only sets the
cursor to now. A run gets at most 100 ids, oldest first; the cursor moves only after that
run has started, so a skipped or refused run never moves it and no mail is passed over. A
run that started but whose cursor wasn't saved (a crash in between) is found at the next
check and its emails count as handed, so no email reaches two runs. A failed poll (or one
whose emails come without a time) backs off (5, 15, 60 minutes, then hourly) and says why
in a plain sentence; reconnecting Gmail makes it check again at once.

Each run is an `employee` job on the routine's own thread, opened by "Routine: <name>".

Routines per person (Level 10): the owner's state of each routine is its `employee_routines`
row. Someone the AI employee is shared with for use has their own state of it in
`employee_routine_people` (off until they turn it on) and their own routine thread; their
runs, polls and cursor are theirs: the job, the poll's token and the Gmail connection are
their own. Their access is checked again at every firing (`who.employee_for`): once it is gone,
the routine is turned off for them and nothing starts.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import AgentIdentity
from zerolag.assistant.models import ACTIVE, AssistantJob, AssistantMessage, AssistantThread
from zerolag.connections import tools as app_tools
from zerolag.connections.service import connection_for
from zerolag.employees import who
from zerolag.employees.identity import routine_title
from zerolag.employees.models import (
    Employee,
    EmployeeRoutine,
    EmployeeRoutinePerson,
    EmployeeScanPage,
)
from zerolag.employees.spec import KIND, routine_limits, routine_messages
from zerolag.employees.tools import FETCH_EMAILS, GMAIL, _when
from zerolag.proxy.limits import is_limit_refusal
from zerolag.proxy.tokens import ModelToken, issue_token

log = logging.getLogger(__name__)

TICK = "employees.tick"
EVERY_MINUTE = "* * * * *"

MAX_IDS = 100  # emails handed to one run
FETCH_PAGE = 500  # Gmail's largest page
MAX_FETCH_PAGES = 10  # per window; a bigger backlog is fetched in narrower time windows
MAX_WINDOWS = 12
# Gmail's search can show an email a little after its time: each check looks back this far
# and leaves out, by id, the emails already handed to a run.
LOOKBACK_S = 10 * 60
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
    try:
        async with sm() as db:
            await db.execute(
                delete(EmployeeScanPage).where(EmployeeScanPage.created_at < now - SCAN_KEEP)
            )
            await db.commit()
    except Exception:
        log.exception("old scan pages couldn't be pruned")  # the routines still run
    for routine_id, person_id, seen in await _due(app, now):
        try:
            await _claim_and_fire(app, routine_id, seen, now, person_id=person_id)
        except Exception:
            log.exception("a routine couldn't be run")


async def _due(app: Any, now: datetime) -> list[tuple[str, str | None, datetime | None]]:
    """(routine id, the person whose state it is or None for the owner's, its next_run_at as
    seen) for each routine to fire now: due ones, and new-mail routines backing off whose
    Gmail has been reconnected since it failed."""
    owners = [(rid, None, seen) for rid, seen in await _owners_due(app, now)]
    return owners + await _people_due(app, now)


async def _owners_due(app: Any, now: datetime) -> list[tuple[str, datetime | None]]:
    async with app.state.sessionmaker() as db:
        base = (
            select(EmployeeRoutine.id, EmployeeRoutine.next_run_at)
            .join(Employee, Employee.id == EmployeeRoutine.employee_id)
            .join(User, User.id == Employee.owner_id)
            .where(
                Employee.status == "active",
                EmployeeRoutine.enabled.is_(True),
                User.disabled_at.is_(None),  # a disabled account's routines wait, unchanged
            )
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
                .join(User, User.id == Employee.owner_id)
                .where(
                    User.disabled_at.is_(None),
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


async def _people_due(app: Any, now: datetime) -> list[tuple[str, str, datetime | None]]:
    """The same for the routines people turned on for themselves. A disabled account's (the
    person's or the agent owner's) wait, unchanged; access is checked when each one fires."""
    owner, person = aliased(User), aliased(User)
    state = EmployeeRoutinePerson
    base = (
        select(state)
        .join(EmployeeRoutine, EmployeeRoutine.id == state.routine_id)
        .join(Employee, Employee.id == EmployeeRoutine.employee_id)
        .join(owner, owner.id == Employee.owner_id)
        .join(person, person.id == state.owner_id)
        .where(
            Employee.status == "active",
            state.enabled.is_(True),
            owner.disabled_at.is_(None),
            person.disabled_at.is_(None),
        )
    )
    async with app.state.sessionmaker() as db:
        due = [
            (row.routine_id, row.owner_id, row.next_run_at)
            for row in (
                await db.scalars(
                    base.where((state.next_run_at.is_(None)) | (state.next_run_at <= now)).order_by(
                        state.next_run_at.asc().nulls_first()
                    )
                )
            ).all()
        ]
        waiting = (
            await db.scalars(
                base.where(EmployeeRoutine.kind == "new_mail", state.next_run_at > now)
            )
        ).all()
        for row in waiting:
            cursor = row.cursor_json or {}
            if not cursor.get("failures"):
                continue
            if await _reconnected(db, row.owner_id, cursor.get("failed_at")):
                due.append((row.routine_id, row.owner_id, row.next_run_at))
    return due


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


State = EmployeeRoutine | EmployeeRoutinePerson


async def _claim_and_fire(
    app: Any,
    routine_id: str,
    seen: datetime | None,
    now: datetime,
    *,
    person_id: str | None = None,
) -> None:
    """Fire the owner's state of the routine, or with `person_id` that person's."""
    model: Any = EmployeeRoutine if person_id is None else EmployeeRoutinePerson
    async with app.state.sessionmaker() as db:
        # The claim: locked only while next_run_at is still what this tick saw. Another
        # tick holding it (or that already moved it) means this one leaves it alone.
        unchanged = model.next_run_at.is_(None) if seen is None else model.next_run_at == seen
        if person_id is None:
            stmt = select(EmployeeRoutine).where(EmployeeRoutine.id == routine_id, unchanged)
        else:
            stmt = select(EmployeeRoutinePerson).where(
                EmployeeRoutinePerson.routine_id == routine_id,
                EmployeeRoutinePerson.owner_id == person_id,
                unchanged,
            )
        state: State | None = await db.scalar(
            stmt.with_for_update(skip_locked=True).execution_options(populate_existing=True)
        )
        if state is None or not state.enabled:
            return
        person = state if isinstance(state, EmployeeRoutinePerson) else None
        routine = state if person is None else await db.get(EmployeeRoutine, routine_id)
        if routine is None:
            return
        assert isinstance(routine, EmployeeRoutine)
        employee = await db.get(Employee, routine.employee_id)
        if employee is None or employee.status != "active":
            return
        if person is not None and not await _still_shared(db, person.owner_id, employee):
            # Their access is gone: off for them (turned on again only by them), nothing runs.
            person.enabled = False
            person.next_run_at = None
            person.last_outcome = who.SHARED_AWAY
            await db.commit()
            return
        if routine.kind == "schedule" and seen is None:
            # Not scheduled yet (new, rescheduled, resumed): its first time from now.
            state.next_run_at = _next_at(routine, now, _poll_s(app))
            await db.commit()
            return
        runner = person.owner_id if person is not None else employee.owner_id
        ran = await _ran_since(db, routine.id, runner, seen) if routine.kind == "schedule" else None
        if ran is not None:
            # A run for this due time started already (the process stopped before the
            # claim was saved): never a second one.
            state.next_run_at = _next_at(routine, now, _poll_s(app))
            if state.last_job_id != ran:
                state.last_job_id = ran
                state.last_outcome = STARTED
            await db.commit()
            return
        await fire(app, db, routine, employee, now, person=person)


async def _still_shared(db: AsyncSession, person_id: str, employee: Employee) -> bool:
    """Whether `person_id` (not its owner) may use this AI employee through a share now."""
    try:
        _employee, access = await who.employee_for(db, person_id, employee.project_id)
    except LookupError:  # SharedAway too
        return False
    return access in ("use", "edit")


def _poll_s(app: Any) -> int:
    return int(app.state.settings.employee_poll_seconds)


async def _thread_id(db: AsyncSession, routine_id: str, runner_id: str) -> str | None:
    """The routine's thread of the person running it (the owner's, or a sharer's own)."""
    return await db.scalar(
        select(AssistantThread.id).where(
            AssistantThread.routine_id == routine_id, AssistantThread.owner_id == runner_id
        )
    )


async def _active_job(db: AsyncSession, thread_id: str) -> str | None:
    return await db.scalar(
        select(AssistantJob.id)
        .where(AssistantJob.thread_id == thread_id, AssistantJob.status.in_(ACTIVE))
        .limit(1)
    )


async def _ran_since(
    db: AsyncSession, routine_id: str, runner_id: str, due: datetime | None
) -> str | None:
    """The job already started for this due time (or later) on the runner's thread, if any."""
    if due is None:
        return None
    thread_id = await _thread_id(db, routine_id, runner_id)
    if thread_id is None:
        return None
    return await db.scalar(
        select(AssistantJob.id)
        .where(AssistantJob.thread_id == thread_id, AssistantJob.created_at >= due)
        .order_by(AssistantJob.created_at.desc())
        .limit(1)
    )


# --- firing one routine -----------------------------------------------------------------------


async def fire(
    app: Any,
    db: AsyncSession,
    routine: EmployeeRoutine,
    employee: Employee,
    now: datetime,
    *,
    manual: bool = False,
    person: EmployeeRoutinePerson | None = None,
) -> tuple[str | None, str]:
    """Run `routine` now: its state (`routine` itself, the owner's, or `person`, someone's it
    is shared with) is locked in `db`'s open transaction, which this commits (or rolls back
    on a concurrency refusal, leaving the routine due). Returns (the job id or None, the
    outcome sentence). `manual` (Run now): a schedule keeps its next time, an active previous
    run raises RoutineBusy, and a refusal is raised as JobRefused."""
    state: State = person if person is not None else routine
    runner = AgentIdentity(
        person.owner_id if person is not None else employee.owner_id, employee.project_id
    )
    person_id = person.owner_id if person is not None else None
    poll_s = _poll_s(app)
    next_at = state.next_run_at if manual and routine.kind == "schedule" else None
    next_at = next_at or _next_at(routine, now, poll_s)
    routine_id = routine.id

    async def settle(outcome: str, when: datetime | None = next_at, **values: Any) -> None:
        state.next_run_at = when
        state.last_outcome = outcome
        for key, value in values.items():
            setattr(state, key, value)
        await db.commit()

    thread_id = await _thread_id(db, routine_id, runner.owner_id)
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
    values_after: dict[str, Any] = {}
    cursor_after: dict | None = None
    count: int | None = None
    if routine.kind == "new_mail":
        raw = state.cursor_json or {}
        if "after" not in raw:
            # The first poll: old mail is left alone (a backfill is its own routine).
            start = int(now.timestamp())
            await settle(FIRST_POLL, cursor_json={"after": start, "since": start, "handed": {}})
            return None, FIRST_POLL
        after, since, handed = _cursor(raw)
        adopted = await _adopt_unsaved_run(app, db, state.last_job_id, thread_id, handed, now)
        if adopted is not None:
            values_after["last_job_id"] = adopted
        fetched, error = await _new_mail(app, runner, max(after - LOOKBACK_S, since), now, handed)
        if error is not None:
            failures = int(raw.get("failures") or 0) + 1
            await settle(
                error,
                now + _backoff(failures),
                cursor_json={
                    **_pruned(after, since, handed),
                    "failures": failures,
                    "failed_at": datetime.now(UTC).isoformat(),
                },
                **values_after,
            )
            return None, error
        for sec, mid in fetched:  # the handed emails' real times
            if mid in handed:
                handed[mid] = sec
        items = [(sec, mid) for sec, mid in fetched if mid not in handed]
        if not items:
            await settle(NO_MAIL, cursor_json=_pruned(after, since, handed), **values_after)
            return None, NO_MAIL
        batch, more = items[:MAX_IDS], len(items) > MAX_IDS
        handed.update({mid: sec for sec, mid in batch})
        cursor_after = _pruned(max(after, batch[-1][0]), since, handed)
        count = len(batch)
        trigger = {"new_email_ids": [mid for _sec, mid in batch], "more_waiting": more}

    try:
        job_id = await _start(app, routine, employee, thread_id, trigger, owner_id=runner.owner_id)
    except jobs.JobRefused as exc:
        sentence = str(exc)
        await db.rollback()  # the claim too: still due
        if sentence in _RETRY:
            await _note(app, routine_id, _RETRY[sentence], person_id=person_id)
            if manual:
                raise
            return None, _RETRY[sentence]
        if sentence == jobs.THREAD_BUSY:
            if manual:
                raise RoutineBusy(RUN_BUSY) from exc
            await _note(app, routine_id, SKIPPED, next_at, person_id=person_id)
            return None, SKIPPED
        await _note(app, routine_id, sentence, next_at, person_id=person_id)
        if manual:
            raise
        return None, sentence
    values: dict[str, Any] = {"last_job_id": job_id, "last_run_at": now}
    if cursor_after is not None:
        values["cursor_json"] = cursor_after  # only now that the run has started
    outcome = started(count)
    await settle(outcome, **values)
    return job_id, outcome


async def _note(
    app: Any,
    routine_id: str,
    outcome: str,
    next_at: datetime | None = None,
    *,
    person_id: str | None = None,
) -> None:
    """Record an outcome on the owner's state of the routine, or on `person_id`'s."""
    values: dict[str, Any] = {"last_outcome": outcome}
    if next_at is not None:
        values["next_run_at"] = next_at
    if person_id is None:
        stmt = update(EmployeeRoutine).where(EmployeeRoutine.id == routine_id)
    else:
        stmt = update(EmployeeRoutinePerson).where(
            EmployeeRoutinePerson.routine_id == routine_id,
            EmployeeRoutinePerson.owner_id == person_id,
        )
    async with app.state.sessionmaker() as db:
        await db.execute(stmt.values(**values))
        await db.commit()


async def _start(
    app: Any,
    routine: EmployeeRoutine,
    employee: Employee,
    thread_id: str,
    trigger: dict | None,
    *,
    owner_id: str | None = None,
) -> str:
    """Open the run on the routine's thread ("Routine: <name>") and start its job, as
    `owner_id` (a person it is shared with) or else the employee's owner. The opening message
    is removed again if the job is refused."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        message_id = await jobs.post_message(
            db, settings, thread_id, "text", {"text": routine_title(routine.name)}
        )
        await db.commit()
    try:
        return await jobs.start_job(
            app,
            owner_id=owner_id or employee.owner_id,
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


# --- the new-mail cursor ---------------------------------------------------------------------


def _cursor(raw: dict) -> tuple[int, int, dict[str, int]]:
    """(the high-water second, the first poll's second: mail before it is never handed,
    {id: second} of the emails handed to runs in the look-back window). An older cursor's
    `seen` ids sit at its second."""
    after = int(raw["after"])
    since = int(raw.get("since") or 0)
    handed = raw.get("handed")
    if isinstance(handed, dict):
        return after, since, {str(k): int(v) for k, v in handed.items()}
    return after, since, {str(x): after for x in raw.get("seen") or []}


def _pruned(after: int, since: int, handed: dict[str, int]) -> dict:
    """The cursor to save: handed ids older than the look-back window are dropped (a query
    never reaches back that far)."""
    floor = after - LOOKBACK_S
    kept = {k: v for k, v in sorted(handed.items()) if v >= floor}
    return {"after": after, "since": since, "handed": kept}


def _trigger_ids(app: Any, job: AssistantJob) -> list[str]:
    """The email ids a routine run was handed (from its sealed first message)."""
    try:
        content = jobs.unseal(job.input_json, app.state.settings)[0]["content"]
        # The trigger is the last block: the owner's instructions before it may hold the tag.
        data = content.rsplit("<untrusted_data>\n", 1)[1].split("\n</untrusted_data>", 1)[0]
        ids = json.loads(data).get("new_email_ids") or []
    except (IndexError, KeyError, TypeError, ValueError, AttributeError):
        return []
    return [str(x) for x in ids if isinstance(x, str)]


async def _adopt_unsaved_run(
    app: Any,
    db: AsyncSession,
    last_job_id: str | None,
    thread_id: str,
    handed: dict[str, int],
    now: datetime,
) -> str | None:
    """A run that started but whose cursor was never saved (the process stopped between the
    job's commit and the claim's): its emails count as handed, so no second run gets them.
    Returns that job's id, or None. Their real times are filled in by the next fetch; until
    then they are kept as of now, so the window never prunes them early."""
    latest = await db.scalar(
        select(AssistantJob)
        .where(AssistantJob.thread_id == thread_id)
        .order_by(AssistantJob.created_at.desc(), AssistantJob.id.desc())
        .limit(1)
    )
    if latest is None or latest.id == last_job_id:
        return None
    for mid in _trigger_ids(app, latest):
        handed.setdefault(mid, int(now.timestamp()))
    return latest.id


# --- polling Gmail ----------------------------------------------------------------------------

# The poll's own token per (person, employee): (plaintext, token id, reuse until).
_POLL_TOKENS: dict[tuple[str, str], tuple[str, str, datetime]] = {}


async def _poll_identity(app: Any, runner: AgentIdentity) -> AgentIdentity:
    """The employee's identity, as the person whose routine polls (its owner, or someone it
    is shared with), with a short-lived `employee` token of theirs for `app_run` only, reused
    for 50 minutes, then replaced (the old one revoked)."""
    identity = AgentIdentity(runner.owner_id, runner.agent_id)
    key = (runner.owner_id, runner.agent_id)
    held = _POLL_TOKENS.get(key)
    real_now = datetime.now(UTC)
    if held is not None and held[2] > real_now:
        return identity.with_token(held[0])
    async with app.state.sessionmaker() as db:
        plaintext, row = await issue_token(
            db,
            runner.owner_id,
            "employee",
            "Employee mail check",
            agent_id=runner.agent_id,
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
        _POLL_TOKENS[key] = (plaintext, row.id, real_now + POLL_TOKEN_REUSE)
    return identity.with_token(plaintext)


def _plain(error: Any) -> str:
    if error in _CONNECTION:
        return GMAIL_NOT_CONNECTED
    if error == _NOT_ALLOWED:
        return GMAIL_NOT_ALLOWED
    if is_limit_refusal(error):
        return error  # a spending refusal (limit, agents' share, disabled): the real cause
    return GMAIL_FAILED


async def _fetch(app: Any, runner: AgentIdentity, args: dict) -> tuple[dict | None, str | None]:
    """One GMAIL_FETCH_EMAILS through the tool gateway as the employee, in the runner's
    account (one app call in their usage): (the page, None) or (None, the plain sentence)."""
    from zerolag.tools.routes import UNAUTHORISED

    data = {"app": GMAIL, "action": FETCH_EMAILS, "args": args}
    body: Any = None
    for _attempt in range(2):
        identity = await _poll_identity(app, runner)
        try:
            with app_tools.uncapped():  # read here, never shown to a model: not cut
                body = await jobs.call_tool(app, identity, app_tools.APP_RUN, data)
        except Exception as exc:  # noqa: BLE001
            log.error("mail check failed: %s", type(exc).__name__)
            return None, GMAIL_FAILED
        if isinstance(body, dict) and body.get("error") == UNAUTHORISED:
            _POLL_TOKENS.pop((runner.owner_id, runner.agent_id), None)  # revoked: a new one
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
    app: Any, runner: AgentIdentity, base: int, now: datetime, handed: dict[str, int]
) -> tuple[list[tuple[int, str]], str | None]:
    """Every email from second `base` (the look-back window before the cursor) on, oldest
    first, as (second, id), handed ones included (the caller leaves them out by id).

    A backlog too big for one window is fetched in narrower time windows from `base`: the
    oldest not-yet-handed mail is always the one handed on, and a window holding only
    handed mail moves on to the next. Emails without a time can't be placed: a page holding
    only such emails is a failed check, never "No new mail."."""
    top = int(now.timestamp()) + 1
    lo, hi = base, None
    seen: dict[str, int] = {}
    for _ in range(MAX_WINDOWS):
        # One second early, whether Gmail's `after:` counts its own second or not.
        query = f"after:{lo - 1}" + (f" before:{hi}" if hi is not None else "")
        found, complete, error = await _window(app, runner, query, lo)
        if error is not None:
            return [], error
        if not complete:
            end = hi if hi is not None else top
            if end - lo <= 1:
                break
            hi = lo + max(1, (end - lo) // 2)
            continue
        seen.update(found)
        if hi is None or any(mid not in handed for mid in found):
            return sorted((sec, mid) for mid, sec in seen.items()), None
        lo, hi = hi, None  # only handed mail in this window: the next one
    return [], TOO_MUCH_MAIL


async def _window(
    app: Any, runner: AgentIdentity, query: str, lo: int
) -> tuple[dict[str, int], bool, str | None]:
    """One time window's emails ({id: second}), whether it fit in MAX_FETCH_PAGES, or the
    failed check's sentence."""
    found: dict[str, int] = {}
    token: str | None = None
    for _page in range(MAX_FETCH_PAGES):
        args: dict[str, Any] = {"query": query, "max_results": FETCH_PAGE, "verbose": False}
        if token:
            args["page_token"] = token
        page, error = await _fetch(app, runner, args)
        if error is not None:
            return {}, False, error
        assert page is not None
        listed = [m for m in page.get("messages") or [] if isinstance(m, dict)]
        untimed = 0
        for message in listed:
            mid = message.get("messageId") or message.get("id")
            ts = _when(message)
            if not isinstance(mid, str) or not mid or ts is None:
                untimed += 1
                continue
            if int(ts) >= lo:
                found[mid] = int(ts)
        if untimed:
            log.warning("mail check: %d of %d emails came without a time", untimed, len(listed))
            if untimed == len(listed):
                return {}, False, GMAIL_FAILED
        token = page.get("nextPageToken") if isinstance(page.get("nextPageToken"), str) else None
        if not token:
            return found, True, None
    return found, False, None


jobs.register_tick(TICK, EVERY_MINUTE, tick)
