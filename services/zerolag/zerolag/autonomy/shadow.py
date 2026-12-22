"""Shadow and canary for AI employees (Level 8): a new version tries real work before it is
theirs.

- Shadow, when the employee can reach outside (any app): the previous version stays pinned and
  keeps doing the jobs. The next `SHADOW_JOBS` jobs it finishes are replayed with the new
  version's rules, every action faked (Level 7's replay: no tool, no gateway tool call, ever
  runs), and both answers are scored (`versions.score.score_reply`, which treats them as
  data). A lower candidate score is scored once more; still lower fails the shadow: the new
  version stays unused and the employee is demoted. Not worse on all of them: the new version
  becomes the one its jobs use, and the canary starts.
- Canary: the first `CANARY_JOBS` jobs on the new version. A job is bad when it ended in an
  error, was rated down, or had an action declined. `CANARY_BAD` bad jobs roll back; otherwise
  the release is watched like any other (`watch.advance_watching`), its window counting from
  the release.
- Neither waits forever: a shadow that hasn't tried `SHADOW_JOBS` jobs after `WINDOW_DAYS`
  closes `not_enough` (the previous version stays, the feedback goes back, nothing is
  demoted); a canary with fewer than `CANARY_JOBS` jobs by then is watched as it stands.

Shadow and canary need the watcher, which runs only with DBOS (`in_use`); without it an
approval makes the new version current at once, as in Level 7."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, on_helper_thread
from zerolag.autonomy import budget, history
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy import watch as watching
from zerolag.autonomy.collect import refused_in
from zerolag.autonomy.models import ReleaseWatch
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees import feedback as employee_feedback
from zerolag.employees import replay
from zerolag.employees.cases import validate_employee_case
from zerolag.employees.identity import NotAnEmployee, load_plan
from zerolag.employees.plan import EmployeePlan
from zerolag.employees.spec import KIND
from zerolag.feedback.models import TRUSTED, FeedbackItem
from zerolag.generate.runner import CapReached, _cap_message
from zerolag.improve import store as improve_store
from zerolag.proxy.limits import is_limit_refusal
from zerolag.versions import revert, runs
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion
from zerolag.versions.score import score_reply

log = logging.getLogger(__name__)

SHADOW_JOBS = 3
CANARY_JOBS = 5
CANARY_BAD = 2
REPLAY_LIFETIME = timedelta(minutes=10)
# A replayed case needs a check; this one always passes (only the scores count here).
_NO_CHECK = {"kind": "max_chars", "value": 1_000_000}

APPROVE_SHADOW = "v{n} will try the next 3 jobs alongside v{p} first."
APPROVE_CANARY = "v{n} takes the next 5 jobs; Zerolag watches them."
CANARY_SENTENCE = "{bad} of v{n}'s first {done} jobs went wrong."
SHADOW_THIN_TITLE = "v{n} of {name} wasn't tried enough"
SHADOW_THIN_BODY = (
    "v{n} tried {done} of the {need} jobs it needed in {days} days, so {name} keeps using v{p}. "
    "The feedback it carried is back in its inbox."
)
SHADOW_FAILED_TITLE = "{name} kept v{p}"
SHADOW_FAILED_BODY = (
    "v{n} answered worse than v{p} on a job it tried alongside it, so {name} keeps using v{p}. "
    "Nothing v{n} did reached your apps."
)


async def reaches_outside(db: AsyncSession, plan: EmployeePlan, employee_project_id: str) -> bool:
    """True when the plan grants any app, or the employee may hand work to others (any Can ask
    row: they act with their own apps): a new version shadows before it acts."""
    from zerolag.handoffs.models import CanAsk

    if plan.apps:
        return True
    listed = await db.scalar(
        select(CanAsk.member_project_id)
        .where(CanAsk.employee_project_id == employee_project_id)
        .limit(1)
    )
    return listed is not None


def in_use(app: Any) -> bool:
    """Shadow and canary run only where the watcher does (DBOS)."""
    return jobs.running(app)


async def release(
    db: AsyncSession,
    app: Any,
    project: Project,
    previous: AgentVersion,
    version: AgentVersion,
    plan: EmployeePlan,
    improvement_id: str | None,
    gate_passed: bool | None,
    actor: str = "owner",
) -> str:
    """An approved employee version starts its shadow (the previous version stays pinned) or,
    when it reaches nothing outside, its canary (it is current from now). Returns the sentence
    for the owner. The caller commits."""
    await watching.close_open(db, project.id, "replaced", datetime.now(UTC))
    n, p = version.number, previous.number
    watch = ReleaseWatch(
        project_id=project.id,
        owner_id=project.owner_id,
        version_number=n,
        previous_number=p,
        kind="rules",
        improvement_id=improvement_id,
        gate_passed=gate_passed,
    )
    if await reaches_outside(db, plan, project.id):
        project.current_version_id = previous.id  # its jobs keep using the previous version
        watch.stage, watch.state = "shadow", {"shadow": []}
        db.add(watch)
        await db.flush()
        return APPROVE_SHADOW.format(n=n, p=p)
    event = await history.record_live(db, project.id, project.owner_id, n, None, actor)
    watch.stage, watch.state, watch.started_at = "canary", {"canary": []}, event.at
    db.add(watch)
    await db.flush()
    return APPROVE_CANARY.format(n=n)


# --- shadow ---------------------------------------------------------------------------------


async def _scores(
    app: Any, owner_id: str, project_id: str, job: str, case_input: str, live: str, cand: str
) -> tuple[int | None, int | None]:
    """(live score, candidate score); a lower candidate is scored once more, both answers. An
    empty candidate answer (it didn't finish) scores 1."""

    async def score(output: str) -> int | None:
        if not output.strip():
            return 1
        return await score_reply(app, owner_id, job, case_input, output, project_id=project_id)

    a, b = await score(live), await score(cand)
    if a is not None and b is not None and b < a:
        again_a, again_b = await score(live), await score(cand)
        if again_a is not None and again_b is not None:
            a, b = again_a, again_b
    return a, b


async def advance_shadow(app: Any, watch_id: str, now: datetime) -> None:
    async with app.state.sessionmaker() as db:
        watch = await db.get(ReleaseWatch, watch_id)
        if watch is None or watch.stage != "shadow":
            await db.commit()
            return
        pid, owner_id = watch.project_id, watch.owner_id
        n, p = watch.version_number, watch.previous_number
        current = await versions_store.current_version(db, pid)
        if current is None or current.number != p:  # the owner moved it
            moved = await watching.close_open(db, pid, "replaced", now)
            await db.commit()
            await revert._write_back(app, moved)
            return
        state = dict(watch.state or {})
        tried = list(state.get("shadow") or [])
        skipped = list(state.get("skipped") or [])
        if now - watching._utc(watch.started_at) >= timedelta(days=watching.WINDOW_DAYS):
            locked = await db.get(ReleaseWatch, watch_id, with_for_update=True)
            moved: list[str] = []
            if locked is not None and locked.stage == "shadow":
                moved = await watching.return_unserved(db, locked)
                locked.stage, locked.outcome, locked.closed_at = "closed", "not_enough", now
                name = await watching._name(db, pid)
                await watching._notice(
                    app,
                    db,
                    locked,
                    "watch_report",
                    SHADOW_THIN_TITLE.format(n=n, name=name),
                    SHADOW_THIN_BODY.format(
                        n=n,
                        p=p,
                        name=name,
                        done=len(tried),
                        need=SHADOW_JOBS,
                        days=watching.WINDOW_DAYS,
                    ),
                    False,
                )
            await db.commit()
            await revert._write_back(app, moved)
            return
        seen = [e["jobId"] for e in tried] + skipped
        candidate = await watching._version(db, pid, n)
        wanted = SHADOW_JOBS - len(tried)
        found = (
            list(
                await db.scalars(
                    select(AssistantJob.id)
                    .where(
                        AssistantJob.agent_id == pid,
                        # the owner's own jobs: another person's run of a shared employee is
                        # theirs, never read to replay
                        AssistantJob.owner_id == owner_id,
                        AssistantJob.kind == KIND,
                        AssistantJob.status == "done",
                        AssistantJob.ended_at > watch.started_at,
                        ~on_helper_thread(),  # a collaborator's tests aren't real traffic
                        or_(
                            AssistantJob.version_number == p,
                            AssistantJob.version_number.is_(None),
                        ),
                        AssistantJob.id.not_in(seen) if seen else true(),
                    )
                    .order_by(AssistantJob.ended_at, AssistantJob.id)
                    .limit(wanted)
                )
            )
            if wanted > 0
            else []
        )
        try:
            plan = (
                await load_plan(db, pid, candidate.prd_version or 0)
                if candidate is not None
                else None
            )
        except NotAnEmployee:
            plan = None
        job_text = await runs._job(db, pid) or (plan.role.instructions if plan else "")
        await db.commit()
    if candidate is None or plan is None:
        return
    if (
        not found
        or await _cap_message(app, owner_id) is not None
        or not await budget.can_spend(app, owner_id, now)
    ):
        return  # nothing new to try, or the owner is at the cap or the budget: later
    worse = False
    for job_id in found:
        try:
            done = await employee_feedback.read_job(app, pid, owner_id, job_id)
        except (employee_feedback.NotFinished, ConnectionsError, ValueError):
            done = None
        case = None
        if done is not None and done["output"]:
            raw = {
                "input": done["input"],
                "history": done["history"],
                "routine": done["routine"],
                "recorded": done["recorded"],
                "checks": [_NO_CHECK],
            }
            try:
                case = validate_employee_case(raw)
            except ValueError:
                case = None
        if case is None:
            skipped.append(job_id)  # it can't be replayed: another job stands in
            continue
        try:
            (result,) = await replay.replay_cases(
                app, owner_id, pid, plan, candidate.rules or "", [case], REPLAY_LIFETIME
            )
            live, cand = await _scores(
                app, owner_id, pid, job_text, case["input"], done["output"], result.output
            )
        except CapReached:
            break
        if live is None or cand is None:
            continue  # the scorer couldn't be reached: this job is tried again next tick
        tried.append({"jobId": job_id, "live": live, "candidate": cand})
        if cand < live:
            worse = True
            break
    async with app.state.sessionmaker() as db:
        watch = await db.get(ReleaseWatch, watch_id, with_for_update=True)
        if watch is None or watch.stage != "shadow":
            await db.commit()
            return
        watch.state = {**(watch.state or {}), "shadow": tried, "skipped": skipped}
        # the owner may have moved the employee during the replay: their move stands
        project = await db.get(Project, pid, with_for_update=True)
        current = await versions_store.current_version(db, pid)
        moved: list[str] = []
        if project is None or current is None or current.number != p:
            moved = await watching.return_unserved(db, watch)
            watch.stage, watch.outcome, watch.closed_at = "closed", "replaced", now
        elif worse:
            name = await watching._name(db, pid)
            watch.stage, watch.outcome, watch.closed_at = "closed", "shadow_failed", now
            await autonomy_store.demote(db, pid, now, settings=app.state.settings)
            # v{n} never served: the feedback it carried isn't fixed (as after a revert to v{p})
            moved = await improve_store.mark_reverted(db, pid, p)
            await watching._notice(
                app,
                db,
                watch,
                "shadow_failed",
                SHADOW_FAILED_TITLE.format(name=name, p=p),
                SHADOW_FAILED_BODY.format(name=name, n=n, p=p),
                True,
            )
        elif len(tried) >= SHADOW_JOBS:
            version = await watching._version(db, pid, n)
            if version is not None:
                project.current_version_id = version.id
                event = await history.record_live(db, pid, owner_id, n, None, "owner")
                watch.stage, watch.started_at = "canary", event.at
                watch.state = {**watch.state, "canary": []}
        await db.commit()
    await revert._write_back(app, moved)


# --- canary ---------------------------------------------------------------------------------


async def _bad(db: AsyncSession, job: AssistantJob) -> bool:
    if job.status == "error" and not is_limit_refusal(job.error):
        return True
    down = await db.scalar(
        select(func.count())
        .select_from(FeedbackItem)
        .where(
            FeedbackItem.project_id == job.agent_id,
            FeedbackItem.run_id == job.id,
            FeedbackItem.rating == "down",
            FeedbackItem.source.in_(TRUSTED),
        )
    )
    if down:
        return True
    return bool(await refused_in(db, job))


async def advance_canary(app: Any, watch_id: str, now: datetime) -> None:
    async with app.state.sessionmaker() as db:
        watch = await db.get(ReleaseWatch, watch_id, with_for_update=True)
        if watch is None or watch.stage != "canary":
            await db.commit()
            return
        n = watch.version_number
        first = list(
            await db.scalars(
                select(AssistantJob)
                .where(
                    AssistantJob.agent_id == watch.project_id,
                    AssistantJob.kind == KIND,
                    AssistantJob.created_at >= watch.started_at,
                    or_(AssistantJob.version_number == n, AssistantJob.version_number.is_(None)),
                    ~on_helper_thread(),
                )
                .order_by(AssistantJob.created_at, AssistantJob.id)
                .limit(CANARY_JOBS)
            )
        )
        results = [
            {"jobId": j.id, "bad": await _bad(db, j)}
            for j in first
            if j.status in ("done", "error", "stopped")
        ]
        watch.state = {**(watch.state or {}), "canary": results}
        bad = sum(1 for r in results if r["bad"])
        late = now - watching._utc(watch.started_at) >= timedelta(days=watching.WINDOW_DAYS)
        if bad < CANARY_BAD and (len(results) >= CANARY_JOBS or late):
            watch.stage = "watching"  # the window counts from the release
        await db.commit()
    if bad >= CANARY_BAD:
        await watching.rollback(
            app,
            watch_id,
            "canary",
            outcome="canary_failed",
            sentence=CANARY_SENTENCE.format(bad=bad, n=n, done=len(results)),
        )
