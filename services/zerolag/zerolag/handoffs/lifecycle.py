"""Hand-offs over their lifetime: a task that stops stops its whole chain, and orphans end.

When a job ends `stopped` or `error` (an `all_jobs` observer hears every job's end), each open
hand-off it made ends too: a `queued` one is `stopped` (nothing starts for it), a `running` one's
job is asked to stop, and that job's own end stops the level below it, so the whole chain stops.
A stopping job's pending approvals expire through the runtime's own stop path. The ended job's
own hand-off row (if it served one) takes its status at once, since its caller may be gone.

The sweep (a tick every minute) ends hand-offs nobody waits on any more, as after a crash
between a hand-off's row being committed and its caller's step being marked done, or when the
caller's wait timed out: a `queued` row whose caller job isn't active or whose caller step
isn't waiting on it is `stopped`; a `running` row's job is asked to stop in the same cases (its
row stops when the job ends); a `running` row whose job already ended takes that job's status.

Locks: a hand-off's own start lock (`handoff_start:<id>`, the one `to_employee.try_start`
holds), never the owner's job lock.
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import ACTIVE, AssistantJob, AssistantStep
from zerolag.handoffs import chain, members
from zerolag.handoffs.models import Handoff
from zerolag.handoffs.to_employee import ENDED, STOPPED, WAITER, WENT_WRONG, settle
from zerolag.runtime.agents import AGENT_TIMEOUT_S

log = logging.getLogger(__name__)

TICK = "handoffs_sweep"
EVERY_MINUTE = "* * * * *"
OPEN = ("queued", "running")
# An agent hand-off's call is over by then, however it went.
AGENT_GRACE = timedelta(seconds=AGENT_TIMEOUT_S + 60)
STOPS_CHAIN = ("stopped", "error")


def _now() -> datetime:
    return jobs._now()


async def on_job_event(job_id: str, event: dict) -> None:
    """A job ended `stopped` or `error`: end the hand-offs it made, and settle its own."""
    if event.get("kind") != "status" or event.get("status") not in STOPS_CHAIN:
        return
    app = jobs.current_app()
    if app is None:
        return
    async with app.state.sessionmaker() as db:
        made = list(
            (
                await db.scalars(
                    select(Handoff.id)
                    .where(Handoff.caller_job_id == job_id, Handoff.status.in_(OPEN))
                    .order_by(Handoff.created_at)
                )
            ).all()
        )
        own = await db.scalar(select(AssistantJob.handoff_id).where(AssistantJob.id == job_id))
    for handoff_id in made:
        await stop(app, handoff_id)
    if own is not None:
        await settle_own(app, own)


async def stop(app: Any, handoff_id: str) -> None:
    """End an open hand-off: `queued` → `stopped`; `running` → its job asked to stop (or, with
    its job already ended, the row takes that job's status)."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        # The start lock: a start in progress finishes first, so its job is seen here.
        key = f"handoff_start:{handoff_id}"
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
        row = await db.scalar(select(Handoff).where(Handoff.id == handoff_id).with_for_update())
        if row is None or row.status in ENDED:
            return
        name = await members.name_of(db, row.owner_id, row.callee_project_id)
        job_id = row.job_id or await db.scalar(
            select(AssistantJob.id).where(AssistantJob.handoff_id == row.id).limit(1)
        )
        job = await db.get(AssistantJob, job_id) if job_id else None
        if job is None:
            row.status, row.ended_at = "stopped", _now()
            stopped = chain.MEMBER_FAILED.format(name=name, reason=STOPPED)
            row.result_json = jobs.seal({"error": stopped}, settings)
        elif job.status in ACTIVE:
            row.status, row.job_id = "running", job.id
            row.started_at = row.started_at or _now()
            await jobs.request_stop(db, row.owner_id, job.id)
        else:
            row.job_id = job.id
            await settle(db, row, job, name, settings)
        await db.commit()


async def settle_own(app: Any, handoff_id: str) -> None:
    """The hand-off's job ended: the row takes its status, answer and cost (once)."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        row = await db.scalar(select(Handoff).where(Handoff.id == handoff_id).with_for_update())
        if row is None or row.status in ENDED:
            return
        job = await db.get(AssistantJob, row.job_id) if row.job_id else None
        if job is None or job.status in ACTIVE:
            return
        name = await members.name_of(db, row.owner_id, row.callee_project_id)
        await settle(db, row, job, name, settings)
        await db.commit()


async def stop_member(db: Any, owner_id: str, project_id: str, settings: Any) -> None:
    """An AI employee was paused: its work for hand-offs stops (its jobs serving one are asked
    to stop; its queued hand-offs end `stopped`); its routine runs and chats finish as before.
    The caller commits. Takes each hand-off's start lock (never the owner's job lock).

    The pause route runs this twice: inside the pause (which holds the employee row) and again
    after it commits, for a hand-off job whose start read the member as active while the first
    pass ran. `try_start` re-reads the member after its start for the same race. Never lock the
    employee row (FOR SHARE/UPDATE) inside `start_job` to close this instead: `try_start` holds
    the hand-off's start lock on another pooled connection while it runs, and this holds the
    employee row while it waits on that lock, so the two would hang."""
    # Everyone's hand-offs to it: the owner's, and those of people running a lead of the
    # owner's shared with them (the member works for them as them).
    ids = (
        await db.scalars(
            select(Handoff.id)
            .where(Handoff.callee_project_id == project_id, Handoff.status == "queued")
            .order_by(Handoff.created_at)
        )
    ).all()
    for handoff_id in ids:
        key = f"handoff_start:{handoff_id}"
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
        row = await db.scalar(select(Handoff).where(Handoff.id == handoff_id).with_for_update())
        if row is None or row.status != "queued":
            continue  # a start won the lock first: its job is stopped below
        name = await members.name_of(db, owner_id, project_id)
        row.status, row.ended_at = "stopped", _now()
        stopped = chain.MEMBER_FAILED.format(name=name, reason=STOPPED)
        row.result_json = jobs.seal({"error": stopped}, settings)
    serving = (
        await db.execute(
            select(AssistantJob.id, AssistantJob.owner_id).where(
                AssistantJob.agent_id == project_id,
                AssistantJob.handoff_id.is_not(None),
                AssistantJob.status.in_(ACTIVE),
            )
        )
    ).all()
    for job_id, job_owner in serving:
        await jobs.request_stop(db, job_owner, job_id)


async def _waited_on(db: Any, row: Handoff, settings: Any) -> bool:
    """The caller's step still waits on this hand-off (or its tool is still running)."""
    step = await db.scalar(
        select(AssistantStep).where(
            AssistantStep.job_id == row.caller_job_id, AssistantStep.seq == row.caller_seq
        )
    )
    if step is None:
        return False
    if step.status in ("pending", "started"):
        return True  # the ask tool hasn't recorded its wait yet
    body = jobs.unseal(step.body_json, settings) or {}
    wait = body.get("wait") or {}
    return body.get("flag") == "wait" and wait.get("kind") == WAITER and wait.get("ref") == row.id


async def sweep(app: Any, now: datetime) -> None:
    """End the hand-offs nobody waits on any more (see the module's note)."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        rows = list(
            (
                await db.scalars(
                    select(Handoff).where(Handoff.status.in_(OPEN)).order_by(Handoff.created_at)
                )
            ).all()
        )
        ending: list[str] = []
        settling: list[str] = []
        for row in rows:
            caller = await db.scalar(
                select(AssistantJob.status).where(AssistantJob.id == row.caller_job_id)
            )
            if row.callee_kind == "agent":
                # One HTTP call with no job of its own (`running` for up to AGENT_TIMEOUT_S):
                # ended only when nobody can be waiting for it any more.
                overdue = row.started_at is None or row.started_at < now - AGENT_GRACE
                if caller not in ACTIVE or overdue or not await _waited_on(db, row, settings):
                    ending.append(row.id)
                continue
            job = await db.get(AssistantJob, row.job_id) if row.job_id else None
            if row.status == "running" and (job is None or job.status not in ACTIVE):
                settling.append(row.id)
                continue
            if caller not in ACTIVE or not await _waited_on(db, row, settings):
                ending.append(row.id)
    for handoff_id in ending:
        try:
            await stop(app, handoff_id)
        except Exception:
            log.exception("an orphaned hand-off couldn't be stopped")
    for handoff_id in settling:
        try:
            await _settle_or_fail(app, handoff_id)
        except Exception:
            log.exception("an ended hand-off couldn't be settled")


async def _settle_or_fail(app: Any, handoff_id: str) -> None:
    """A running row whose job ended takes its status; with no job at all it failed."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        row = await db.scalar(select(Handoff).where(Handoff.id == handoff_id).with_for_update())
        if row is None or row.status != "running" or row.job_id is not None:
            missing = False
        else:
            missing = True
            name = await members.name_of(db, row.owner_id, row.callee_project_id)
            failed = chain.MEMBER_FAILED.format(name=name, reason=WENT_WRONG)
            row.status, row.ended_at = "failed", _now()
            row.result_json = jobs.seal({"error": failed}, settings)
            await db.commit()
    if not missing:
        await settle_own(app, handoff_id)


jobs.register_observer(on_job_event, all_jobs=True)
jobs.register_tick(TICK, EVERY_MINUTE, sweep)
