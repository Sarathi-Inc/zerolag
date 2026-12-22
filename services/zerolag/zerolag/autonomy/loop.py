"""The loop (Level 8): an agent starts an improvement by itself, within a budget.

The watcher tick calls `consider` for each watched agent, under its per-project lock, after
its watch has moved on. Nothing starts unless improving by itself is allowed
(`store.improvements_allowed`), the agent is a chat or io agent or an AI employee, no
improvement is running or waiting for review, no build, deploy or test run is going, today's
automatic improvement hasn't been started yet, and the owner has spent less than the budget's
share of their daily cap (`budget`). Then the first trigger that holds starts one:

1. `fixes`: at least `FIXES_WAITING` feedback items made into Learn cases are waiting.
2. `weekly`: in the agent's own hour of the week (agents are spread over the week), once a
   week, every saved case runs on the current version and the run is stored; a case that
   passed in the version's last stored run and fails now (twice) starts one.
3. `drift`: with no release being watched, the current version did worse over the last 7 days
   than over the 7 before (the watch's own rules, with at least `JUDGE_MIN_RUNS` runs in
   each).
4. `tidy`: at most once per `tidy.TIDY_EVERY`, a learned rule nobody needed for 90 days
   (`tidy.stale_item`) is proposed for removal; the proposal always waits for the owner.

The day's slot is spent only once an improvement has started; one that fails later isn't
retried until the next UTC day. Nothing here runs without DBOS (the watcher doesn't).

A proposal of the agent's own that a shutdown or restart left in review undecided is decided
first (`decide.after_review`).

`handle_quiet_drift`: a drift improvement that found every saved test passing turns the
owner's own waiting corrections into Learn cases (through the owner's "Add as test") and
leaves a few bad runs in the inbox for the owner. The agent never writes an expected answer."""

import hashlib
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select

from zerolag.assistant import runtime as jobs
from zerolag.autonomy import budget, notices, tidy
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy.collect import the_owners_run, window_stats
from zerolag.autonomy.models import AgentAutonomy, AgentRun, ReleaseWatch
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees.models import Employee
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import TRUSTED, FeedbackItem
from zerolag.generate.build import build_running
from zerolag.generate.models import Build
from zerolag.generate.runner import CapReached, SearchUnavailable, StartFailed
from zerolag.improve import run as improve_run
from zerolag.improve import start as improve_start
from zerolag.improve.models import Improvement
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions import store as versions_store
from zerolag.versions.models import SavedCase

log = logging.getLogger(__name__)

FIXES_WAITING = 3
WEEK = timedelta(days=7)
# The weekly re-run is due an hour early, so it keeps its hour of the week though ticks drift.
WEEK_SLACK = timedelta(hours=1)
HOURS_IN_WEEK = 7 * 24
DRIFT_KEPT = 5  # bad runs left in the inbox when drift finds every test passing

DRIFT_TITLE = "{name} is doing worse than it used to"
DRIFT_BODY = (
    "{name} is doing worse than it used to, but every saved test passes. Zerolag added {k} of "
    "your corrections as tests and left {m} runs in its inbox for you to look at."
)


def in_use(app: Any) -> bool:
    """The loop runs only where the watcher does (DBOS)."""
    return jobs.running(app)


def weekly_slot(project_id: str) -> tuple[int, int]:
    """The agent's (UTC weekday, hour) for its weekly re-run, from a stable hash of its id."""
    n = int(hashlib.sha256(project_id.encode()).hexdigest()[:8], 16) % HOURS_IN_WEEK
    return n // 24, n % 24


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# --- may it start? --------------------------------------------------------------------------


async def _ready(app: Any, project_id: str, now: datetime) -> str | None:
    """The owner's id when the agent may start an improvement now (see the module), else
    None."""
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project_id)
        if project is None or not await autonomy_store.improvements_allowed(db, project_id):
            await db.commit()
            return None
        owner_id = project.owner_id
        version = await versions_store.current_version(db, project_id)
        build = (
            await db.get(Build, version.build_id)
            if version is not None and version.build_id is not None
            else None
        )
        template = await improve_start.plan_template(db, project_id, build)
        if version is None or template not in improve_start.IMPROVE_TEMPLATES:
            await db.commit()
            return None
        rows = list(
            await db.scalars(
                select(Improvement).where(
                    Improvement.project_id == project_id,
                    Improvement.status.in_(("running", "review")),
                )
            )
        )
        for row in rows:
            improve_run.end_if_interrupted(row)  # cut off by a restart
        open_ = any(r.status in ("running", "review") for r in rows)
        auto = await db.get(AgentAutonomy, project_id)
        spent_today = (
            auto is not None
            and auto.auto_day == now.astimezone(UTC).date()
            and auto.auto_started >= budget.MAX_PER_DAY
        )
        building = project.status == "building"
        await db.commit()
    if open_ or spent_today or building or build_running(project_id):
        return None
    if runs.busy(project_id) or project_id in app.state.deploys:
        return None
    if not await budget.can_spend(app, owner_id, now):
        return None
    return owner_id


# --- the triggers ---------------------------------------------------------------------------


async def waiting_fixes(db: Any, project_id: str) -> int:
    """Feedback items made into Learn cases and waiting for an improvement (owner's and
    callers' alike)."""
    return (
        await db.scalar(
            select(func.count())
            .select_from(FeedbackItem)
            .join(SavedCase, SavedCase.id == FeedbackItem.case_id)
            .where(
                FeedbackItem.project_id == project_id,
                FeedbackItem.status == "case_added",
                SavedCase.pool == "learn",
            )
        )
    ) or 0


async def _fixes(app: Any, project_id: str) -> bool:
    async with app.state.sessionmaker() as db:
        n = await waiting_fixes(db, project_id)
        await db.commit()
    return n >= FIXES_WAITING


def _weekly_due(weekly_at: datetime | None, project_id: str, now: datetime) -> bool:
    if weekly_at is not None and now - _utc(weekly_at) <= WEEK - WEEK_SLACK:
        return False
    at = now.astimezone(UTC)
    return (at.weekday(), at.hour) == weekly_slot(project_id)


async def _weekly(app: Any, project_id: str, owner_id: str, now: datetime) -> bool:
    """Run the weekly re-run when it is due (see the module); True when a case broke."""
    async with app.state.sessionmaker() as db:
        auto = await autonomy_store.ensure_row(db, project_id, owner_id)
        if not _weekly_due(auto.weekly_at, project_id, now):
            await db.commit()
            return False
        auto.weekly_at = now  # due again next week, whatever happens to this run
        version = await versions_store.current_version(db, project_id)
        before = (
            await runs.last_passed(db, app.state.settings, project_id, version.number)
            if version is not None
            else {}
        )
        await db.commit()
    if version is None or not runs.reserve(project_id):
        return False
    try:
        results = await runs.run_saved(app, project_id, owner_id, version.build_id)
        broke = [
            str(r["caseId"]) for r in results if not r.get("passed") and before.get(r["caseId"])
        ]
        if broke:  # once more on those: a case that passes again only flickered
            again = {
                r["caseId"]: r
                for r in await runs.run_saved(app, project_id, owner_id, version.build_id, broke)
            }
            results = [again.get(r["caseId"], r) for r in results]
            broke = [cid for cid in broke if cid in again and not again[cid].get("passed")]
        await runs.store_run(app, project_id, owner_id, version.number, results)
    except (
        CapReached,
        StartFailed,
        SearchUnavailable,
        ConnectionsError,
        runs.NoVersion,
        TimeoutError,
    ) as e:
        log.info("the weekly re-run of %s didn't finish (%s)", project_id, type(e).__name__)
        return False
    finally:
        runs.release(project_id)
    return bool(broke)


async def _drifting(app: Any, project_id: str, now: datetime) -> bool:
    """The current version did worse over the last week than the week before, with no release
    being watched and no drift improvement started in the last week."""
    from zerolag.autonomy import watch  # it reverts and redeploys, which import the runtime

    async with app.state.sessionmaker() as db:
        watching = await db.scalar(
            select(ReleaseWatch.id)
            .where(ReleaseWatch.project_id == project_id, ReleaseWatch.stage != "closed")
            .limit(1)
        )
        recent = await db.scalar(
            select(Improvement.id)
            .where(
                Improvement.project_id == project_id,
                Improvement.trigger == "drift",
                Improvement.created_at > now - WEEK,
            )
            .limit(1)
        )
        version = await versions_store.current_version(db, project_id)
        if watching is not None or recent is not None or version is None:
            await db.commit()
            return False
        new = await window_stats(db, project_id, version.number, now - WEEK, now)
        base = await window_stats(db, project_id, version.number, now - 2 * WEEK, now - WEEK)
        await db.commit()
    if new.runs < watch.JUDGE_MIN_RUNS or base.runs < watch.JUDGE_MIN_RUNS:
        return False
    return watch.verdict(new, base) is not None


_tidy_checked: dict[str, date] = {}  # agent -> the UTC day it was last looked at, this process


async def _tidy_due(app: Any, project_id: str, now: datetime) -> bool:
    """No tidy proposal in the last `tidy.TIDY_EVERY`, and a rule nobody needed. Finding one
    reads every version's rules, so it is looked for at most once a day."""
    today = now.astimezone(UTC).date()
    if _tidy_checked.get(project_id) == today:
        return False
    async with app.state.sessionmaker() as db:
        auto = await db.get(AgentAutonomy, project_id)
        tidy_at = auto.tidy_at if auto is not None else None
        due = tidy_at is None or now - _utc(tidy_at) >= tidy.TIDY_EVERY
        stale = await tidy.stale_item(db, project_id, now) if due else None
        await db.commit()
    if due:
        _tidy_checked[project_id] = today
    return stale is not None


# --- the step -------------------------------------------------------------------------------


async def _start(app: Any, project_id: str, owner_id: str, trigger: str, now: datetime) -> bool:
    try:
        await improve_start.start(app, project_id, trigger)
    except improve_start.Refused as e:
        log.info("%s didn't start a %s improvement: %s", project_id, trigger, e.sentence)
        return False
    async with app.state.sessionmaker() as db:
        auto = await autonomy_store.ensure_row(db, project_id, owner_id)
        await budget.take_slot(db, auto, now)
        if trigger == "tidy":
            auto.tidy_at = now
        await db.commit()
    return True


async def _decide_undecided(app: Any, project_id: str) -> None:
    """A proposal of the agent's own left in review undecided (a shutdown or a restart cut its
    decision off) is decided now: released, or left for the owner with a notice."""
    from zerolag.autonomy import decide  # it releases, which imports the runtime

    async with app.state.sessionmaker() as db:
        iid = await decide.undecided(db, project_id)
        await db.commit()
    if iid is not None and not improve_run.deciding(iid):
        await decide.after_review(app, iid)


async def consider(app: Any, project_id: str, now: datetime) -> str | None:
    """Start at most one improvement of the agent (see the module); returns its trigger, or
    None."""
    if not in_use(app):
        return None
    await _decide_undecided(app, project_id)
    owner_id = await _ready(app, project_id, now)
    if owner_id is None:
        return None
    trigger: str | None = None
    if await _fixes(app, project_id):
        trigger = "fixes"
    elif await _weekly(app, project_id, owner_id, now):
        # the re-run spent too: the budget is read again before the improvement starts
        trigger = "weekly" if await budget.can_spend(app, owner_id, now) else None
    elif await _drifting(app, project_id, now):
        trigger = "drift"
    elif await _tidy_due(app, project_id, now):
        trigger = "tidy"
    if trigger is None:
        return None
    return trigger if await _start(app, project_id, owner_id, trigger, now) else None


# --- drift with every test passing ------------------------------------------------------------


async def _owner_corrections(db: Any, settings: Any, project_id: str) -> list[FeedbackItem]:
    """The owner's own (and co-editors') thumbs-down items with a correction and a drafted
    case, waiting."""
    items = await db.scalars(
        select(FeedbackItem)
        .where(
            FeedbackItem.project_id == project_id,
            FeedbackItem.source.in_(TRUSTED),
            FeedbackItem.rating == "down",
            FeedbackItem.status == "case_waiting",
            FeedbackItem.case_id.is_(None),
            FeedbackItem.draft_ciphertext.is_not(None),
        )
        .order_by(FeedbackItem.created_at, FeedbackItem.id)
    )
    out = []
    for item in items:
        try:
            correction = feedback_store.content_of(item, settings).get("correction")
        except ConnectionsError:
            continue
        if isinstance(correction, str) and correction.strip():
            out.append(item)
    return out


async def _bad_runs(
    db: Any, project_id: str, owner_id: str, version_number: int, now: datetime
) -> list[str]:
    """Up to `DRIFT_KEPT` runs of the version in the last week that failed or that callers
    rated down, newest first, leaving out runs the owner rated or already in the inbox, and
    other people's runs of a shared AI employee."""
    caller_downs = select(FeedbackItem.run_id).where(
        FeedbackItem.project_id == project_id,
        # callers' ratings, and send-backs from the owner's other agents
        FeedbackItem.source.in_(("caller", "handoff")),
        FeedbackItem.rating == "down",
    )
    kept = select(FeedbackItem.run_id).where(
        FeedbackItem.project_id == project_id,
        FeedbackItem.source.in_(("owner", "editor", "rollback", "drift", "token")),
    )
    return list(
        await db.scalars(
            select(AgentRun.run_id)
            .where(
                AgentRun.project_id == project_id,
                AgentRun.version_number == version_number,
                AgentRun.created_at >= now - WEEK,
                or_(AgentRun.failed.is_(True), AgentRun.run_id.in_(caller_downs)),
                AgentRun.run_id.not_in(kept),
                the_owners_run(owner_id),
            )
            .order_by(AgentRun.created_at.desc())
            .limit(DRIFT_KEPT)
        )
    )


async def handle_quiet_drift(app: Any, project_id: str, now: datetime) -> None:
    """A drift improvement found every saved test passing (see the module)."""
    from zerolag.autonomy import watch  # it reverts and redeploys, which import the runtime

    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project_id)
        version = await versions_store.current_version(db, project_id)
        if project is None or version is None:
            await db.commit()
            return
        owner_id, name, number = project.owner_id, project.title, version.number
        employee = (
            await db.scalar(select(Employee.id).where(Employee.project_id == project_id))
            is not None
        )
        added = 0
        for item in await _owner_corrections(db, settings, project_id):
            draft = feedback_store.draft_of(item, settings)
            if draft is None:
                continue
            try:
                async with db.begin_nested():  # a refused add leaves nothing half-written
                    await feedback_store.add_as_test(db, settings, project, item, draft, "learn")
            except (saved.CaseRefused, ConnectionsError) as e:
                log.info("a correction of %s wasn't added as a test (%s)", project_id, e)
                continue
            added += 1
        bad = await _bad_runs(db, project_id, owner_id, number, now)
        await db.commit()
    contents = await watch._bad_contents(app, project_id, owner_id, employee, bad)
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project_id, with_for_update=True)
        if project is None:
            await db.commit()
            return
        left = 0
        for run_id, content in contents.items():
            if not await feedback_store.make_room(db, project_id):
                break
            try:
                sealed = feedback_store.seal_content(content, settings)
            except ConnectionsError:
                log.warning("drift runs of %s not kept: no key to seal them", project_id)
                break
            db.add(
                FeedbackItem(
                    project_id=project_id,
                    owner_id=owner_id,
                    source="drift",
                    run_id=run_id,
                    rating="down",
                    content_ciphertext=sealed,
                    version_number=number,
                )
            )
            await db.flush()
            left += 1
        await notices.add(
            db,
            owner_id,
            project_id,
            "drift",
            DRIFT_TITLE.format(name=name),
            DRIFT_BODY.format(name=name, k=added, m=left),
            False,
            settings=settings,
        )
        await db.commit()
