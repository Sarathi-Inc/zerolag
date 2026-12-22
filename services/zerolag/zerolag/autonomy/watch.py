"""Watch windows (Level 8): every release is watched on real runs, and a rules-only release
that makes things worse is rolled back by itself.

- A new deploy event (the owner's deploy, rebuild, approval or revert, or an automatic
  release; never the agent's own rollback) opens a watch: `rules` for an approved improvement on the same plan as the
  version before it, live for the first time; `owner` otherwise. A watch still open closes
  `replaced`: the agent never rolls back to a version the owner has moved off.
- Judged once the new version has `JUDGE_MIN_RUNS` runs, against the previous version's last
  `BASELINE_DAYS` before the release (`verdict`). A `rules` release that got worse rolls back;
  an owner's is reported once, never undone. A rollback also needs `JUDGE_MIN_RUNS` runs of the
  previous version in that baseline (owner decision 2026-12-14): with fewer, a `rules` release
  that got worse is reported, never rolled back (emailed as `needs_you` when the agent released
  it by itself), and it doesn't count as a clean release towards Automatic.
- The window closes at `WINDOW_RUNS` runs or `WINDOW_DAYS`, whichever first, and never before
  `WINDOW_MIN_HOURS`: `clean`, or `not_enough` with fewer than `JUDGE_MIN_RUNS` runs (an agent
  stopped mid-window keeps its clock and is never judged on fewer).
- A rollback goes through the owner's Revert code with actor `agent`; up to 5 bad runs of the
  window go to the feedback inbox (source `rollback`, never sorted, never an anchor) for the
  owner to turn into tests; the agent is demoted. A redeploy that fails closes the watch
  `rollback_failed` with one notice, and isn't tried again.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.models import AssistantJob
from zerolag.assistant.runtime import unseal
from zerolag.autonomy import history, notices
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy.collect import Stats, is_read, the_owners_run, window_stats
from zerolag.autonomy.models import AgentRun, DeployEvent, ReleaseWatch
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees import feedback as employee_feedback
from zerolag.employees.models import Employee
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.models import Build
from zerolag.improve.models import Improvement
from zerolag.proxy.limits import is_limit_refusal
from zerolag.runtime import activity, deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import revert
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentChange, AgentVersion

log = logging.getLogger(__name__)

WINDOW_RUNS = 30
WINDOW_DAYS = 7
WINDOW_MIN_HOURS = 24
JUDGE_MIN_RUNS = 20
BASELINE_DAYS = 7
FAILED_RISE = 0.10  # failed-run share, in points
COUNT_MIN = 3  # thumbs-down, tool errors or refusals before "doubled" counts
COST_RISE = 0.5
REPEAT_DAYS = 14
BAD_RUNS_KEPT = 5

REASONS = {
    "failed": "More runs failed on v{n} than on v{p}.",
    "thumbs_down": "More replies were rated down on v{n} than on v{p}.",
    "tool_errors": "Tools failed more often on v{n} than on v{p}.",
    "refused": "More of v{n}'s actions were declined than v{p}'s.",
    "cost": "v{n} cost over 50% more per run than v{p}.",
}

ROLLED_BACK_TITLE = "{name} rolled back to v{p}"
ROLLED_BACK_BODY = (
    "{name} went back to v{p} by itself. {sentence} Up to {kept} runs that went wrong are in "
    "its feedback inbox for you to look at."
)
ROLLBACK_FAILED_TITLE = "{name} couldn't finish rolling back"
ROLLBACK_FAILED_BODY = (
    "{name} tried to go back to v{p} by itself ({sentence}), but redeploying it didn't "
    "finish. v{p} is its current version; deploy it again from the Deploy tab."
)
REPORT_WORSE_TITLE = "v{n} of {name} is doing worse than v{p}"
REPORT_WORSE_BODY = "{sentence} Zerolag doesn't undo your own changes; revert it if you want."
REPORT_CLEAN_TITLE = "v{n} of {name} looks fine"
REPORT_CLEAN_BODY = "v{n} ran {runs} times without doing worse than v{p}."
REPORT_REPORTED_BODY = "v{n} ran {runs} times. {sentence}"
REPORT_THIN_BASE_BODY = (
    "{sentence} v{p} ran only {base} times before it, too few to be sure, so {name} didn't go "
    "back by itself. Revert it if you want."
)
REPORT_THIN_TITLE = "v{n} of {name} wasn't used enough to judge"
REPORT_THIN_BODY = (
    "v{n} ran {runs} times in its first {days} days; Zerolag needs {need} runs to compare it "
    "with v{p}."
)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _share(count: int, runs: int) -> float:
    return count / runs if runs else 0.0


def verdict(new: Stats, base: Stats) -> str | None:
    """The first reason to roll back, or None. Nothing is judged without baseline runs."""
    if new.runs == 0 or base.runs == 0:
        return None
    if _share(new.failed, new.runs) - _share(base.failed, base.runs) > FAILED_RISE:
        return "failed"
    for key in ("thumbs_down", "tool_errors", "refused"):
        n, b = getattr(new, key), getattr(base, key)
        if n >= COUNT_MIN and _share(n, new.runs) >= 2 * _share(b, base.runs):
            return key
    if (
        new.mean_cost is not None
        and base.mean_cost is not None
        and base.mean_cost > 0
        and new.mean_cost > base.mean_cost * (1 + COST_RISE)
    ):
        return "cost"
    return None


def reason_sentence(key: str, n: int, p: int | None) -> str:
    return REASONS[key].format(n=n, p=p)


async def _plan_of(db: AsyncSession, version: AgentVersion) -> int | None:
    if version.build_id is None:
        return version.prd_version
    return await db.scalar(select(Build.prd_version).where(Build.id == version.build_id))


async def _version(db: AsyncSession, project_id: str, number: int) -> AgentVersion | None:
    return await db.scalar(
        select(AgentVersion).where(
            AgentVersion.project_id == project_id, AgentVersion.number == number
        )
    )


async def open_watch(db: AsyncSession, project_id: str) -> ReleaseWatch | None:
    return await db.scalar(
        select(ReleaseWatch)
        .where(ReleaseWatch.project_id == project_id, ReleaseWatch.stage != "closed")
        .with_for_update()
    )


async def return_unserved(db: AsyncSession, watch: ReleaseWatch) -> list[str]:
    """A version that ends its shadow without ever serving (it failed, ran out of time or was
    replaced) didn't fix what it carried: its live feedback reads reverted, as after a revert.
    Nothing moves when it is the current version (the owner reverted onto it). Returns the ids
    moved; the caller commits."""
    current = await versions_store.current_version(db, watch.project_id)
    if current is not None and current.number == watch.version_number:
        return []
    moved: list[str] = []
    for item in await db.scalars(
        select(FeedbackItem).where(
            FeedbackItem.project_id == watch.project_id,
            FeedbackItem.status == "live",
            FeedbackItem.version_number == watch.version_number,
        )
    ):
        feedback_store.set_status(item, "reverted")
        moved.append(item.id)
    return moved


async def close_open(db: AsyncSession, project_id: str, outcome: str, now: datetime) -> list[str]:
    """Close the agent's open watch with `outcome`. A shadow closed this way gives back its
    feedback (`return_unserved`); returns the ids moved (the sync writes them back)."""
    watch = await open_watch(db, project_id)
    if watch is None:
        return []
    moved = await return_unserved(db, watch) if watch.stage == "shadow" else []
    watch.stage, watch.outcome, watch.closed_at = "closed", outcome, now
    await db.flush()
    return moved


async def open_for_event(db: AsyncSession, event: DeployEvent) -> ReleaseWatch | None:
    """The watch on the release `event` made, or None: the agent's own rollback, the agent's
    first version (nothing to compare it with), or the same version again. Any open watch
    closes `replaced`. An automatic release (actor `agent`, not a rollback) is watched like the
    owner's approval. The caller commits."""
    if event.rollback:
        return None
    before = await db.scalar(
        select(DeployEvent)
        .where(
            DeployEvent.project_id == event.project_id,
            or_(
                DeployEvent.at < event.at,
                and_(DeployEvent.at == event.at, DeployEvent.id < event.id),
            ),
        )
        .order_by(DeployEvent.at.desc(), DeployEvent.id.desc())
        .limit(1)
    )
    await close_open(db, event.project_id, "replaced", event.at)
    if before is None or before.version_number == event.version_number:
        return None
    version = await _version(db, event.project_id, event.version_number)
    previous = await _version(db, event.project_id, before.version_number)
    live_before = await db.scalar(
        select(DeployEvent.id)
        .where(
            DeployEvent.project_id == event.project_id,
            DeployEvent.version_number == event.version_number,
            DeployEvent.at < event.at,
        )
        .limit(1)
    )
    # The owner's Revert onto it (even onto a version never live, such as one in shadow) is
    # the owner's move: watched and reported, never undone. Their personal token's too.
    reverted_onto = await db.scalar(
        select(AgentChange.id)
        .where(
            AgentChange.project_id == event.project_id,
            AgentChange.kind == "revert",
            AgentChange.actor.in_(("owner", "token")),
            AgentChange.version_number == event.version_number,
            AgentChange.created_at >= before.at,
            AgentChange.created_at <= event.at,
        )
        .limit(1)
    )
    rules = (
        version is not None
        and previous is not None
        and version.kind == "improve"
        and live_before is None  # a revert back to it is the owner's move
        and reverted_onto is None
        and await _plan_of(db, version) == await _plan_of(db, previous)
    )
    improvement = await db.scalar(
        select(Improvement).where(
            Improvement.project_id == event.project_id,
            Improvement.version_number == event.version_number,
            Improvement.status == "approved",
        )
    )
    watch = ReleaseWatch(
        project_id=event.project_id,
        owner_id=event.owner_id,
        version_number=event.version_number,
        previous_number=before.version_number,
        kind="rules" if rules else "owner",
        stage="watching",
        improvement_id=improvement.id if improvement else None,
        gate_passed=improvement.gate_passed if improvement else None,
        state={},
        started_at=event.at,
    )
    db.add(watch)
    await db.flush()
    return watch


async def _name(db: AsyncSession, project_id: str) -> str:
    return await db.scalar(select(Project.title).where(Project.id == project_id)) or "Your agent"


async def _released_by_agent(db: AsyncSession, watch: ReleaseWatch) -> bool:
    """Whether the watched release was the agent's own (released by itself)."""
    if watch.improvement_id is None:
        return False
    row = await db.get(Improvement, watch.improvement_id)
    return row is not None and row.released_by == "agent"


async def _notice(
    app: Any, db: AsyncSession, watch: ReleaseWatch, kind: str, title: str, body: str, email: bool
) -> None:
    await notices.add(
        db,
        watch.owner_id,
        watch.project_id,
        kind,
        title,
        body,
        email,
        settings=app.state.settings,
    )


async def _new_events(app: Any, project_id: str, now: datetime) -> None:
    """Open a watch for the newest deploy event when none covers it yet, only for an agent
    whose runs are read (a watch elsewhere could only ever report 0 runs)."""
    async with app.state.sessionmaker() as db:
        event = await history.last_event(db, project_id)
        if (
            event is None
            or _utc(event.at) < now - timedelta(days=WINDOW_DAYS)
            or not await is_read(db, project_id)
        ):
            await db.commit()
            return
        covered = await db.scalar(
            select(ReleaseWatch.id)
            .where(ReleaseWatch.project_id == project_id, ReleaseWatch.started_at >= event.at)
            .limit(1)
        )
        if covered is None:
            await open_for_event(db, event)
        await db.commit()


async def advance(app: Any, project_id: str, now: datetime) -> None:
    """The watcher's step for one agent: a new release gets its watch; the open watch moves on."""
    await _new_events(app, project_id, now)
    async with app.state.sessionmaker() as db:
        watch = await db.scalar(
            select(ReleaseWatch).where(
                ReleaseWatch.project_id == project_id, ReleaseWatch.stage != "closed"
            )
        )
        await db.commit()
    if watch is None:
        return
    if watch.stage == "watching":
        await advance_watching(app, watch.id, now)
        return
    from zerolag.autonomy import shadow  # it replays jobs, which import the employee runtime

    if watch.stage == "shadow":
        await shadow.advance_shadow(app, watch.id, now)
    elif watch.stage == "canary":
        await shadow.advance_canary(app, watch.id, now)


async def advance_watching(app: Any, watch_id: str, now: datetime) -> None:
    async with app.state.sessionmaker() as db:
        watch = await db.get(ReleaseWatch, watch_id, with_for_update=True)
        if watch is None or watch.stage != "watching":
            await db.commit()
            return
        started = _utc(watch.started_at)
        new = await window_stats(db, watch.project_id, watch.version_number, started, None)
        reason = None
        base_runs = 0
        if new.runs >= JUDGE_MIN_RUNS and watch.previous_number is not None:
            base = await window_stats(
                db,
                watch.project_id,
                watch.previous_number,
                started - timedelta(days=BASELINE_DAYS),
                started,
            )
            reason, base_runs = verdict(new, base), base.runs
        if reason is not None and watch.kind == "rules" and base_runs >= JUDGE_MIN_RUNS:
            await db.commit()
            await rollback(app, watch_id, reason)
            return
        name = await _name(db, watch.project_id)
        n, p = watch.version_number, watch.previous_number
        state = dict(watch.state or {})
        if reason is not None and not state.get("reported"):
            sentence = reason_sentence(reason, n, p)
            thin = watch.kind == "rules"
            body = (
                REPORT_THIN_BASE_BODY.format(sentence=sentence, p=p, base=base_runs, name=name)
                if thin
                else REPORT_WORSE_BODY.format(sentence=sentence)
            )
            # A change the agent released by itself that is doing worse needs the owner: it is
            # emailed (Zerolag's own sentences only, never run or feedback text).
            by_itself = thin and await _released_by_agent(db, watch)
            await _notice(
                app,
                db,
                watch,
                "needs_you" if by_itself else "watch_report",
                REPORT_WORSE_TITLE.format(n=n, p=p, name=name),
                body,
                by_itself,
            )
            watch.state = {**state, "reported": True, "reason": reason}
        age = now - started
        if (new.runs >= WINDOW_RUNS or age >= timedelta(days=WINDOW_DAYS)) and age >= timedelta(
            hours=WINDOW_MIN_HOURS
        ):
            enough = new.runs >= JUDGE_MIN_RUNS
            watch.stage, watch.closed_at = "closed", now
            watch.outcome = "clean" if enough else "not_enough"
            # A release reported worse (kept only because its baseline was too thin to judge)
            # finished its window, but it isn't a clean release and doesn't earn Automatic.
            worse = bool((watch.state or {}).get("reason"))
            if watch.kind == "rules" and watch.gate_passed and not worse:
                from zerolag.autonomy import decide  # it releases, which imports this module

                row = await autonomy_store.ensure_row(db, watch.project_id, watch.owner_id)
                row.clean_releases += 1
                await decide.promote_if_ready(
                    db, watch.project_id, now, settings=app.state.settings
                )
            reported = (watch.state or {}).get("reason")
            if not enough:
                title = REPORT_THIN_TITLE.format(n=n, name=name)
                body = REPORT_THIN_BODY.format(
                    n=n, p=p, runs=new.runs, days=WINDOW_DAYS, need=JUDGE_MIN_RUNS
                )
            elif reported:
                title = REPORT_WORSE_TITLE.format(n=n, p=p, name=name)
                body = REPORT_REPORTED_BODY.format(
                    n=n, runs=new.runs, sentence=reason_sentence(reported, n, p)
                )
            else:
                title = REPORT_CLEAN_TITLE.format(n=n, name=name)
                body = REPORT_CLEAN_BODY.format(n=n, p=p, runs=new.runs)
            await _notice(app, db, watch, "watch_report", title, body, False)
        await db.commit()


# --- rollback -------------------------------------------------------------------------------


async def _bad_runs(db: AsyncSession, watch: ReleaseWatch) -> list[str]:
    """Up to `BAD_RUNS_KEPT` runs of the window that failed or were rated down, newest first."""
    downs = select(FeedbackItem.run_id).where(
        FeedbackItem.project_id == watch.project_id,
        FeedbackItem.rating == "down",
        FeedbackItem.source.in_(("owner", "editor", "caller", "handoff")),
    )
    return list(
        await db.scalars(
            select(AgentRun.run_id)
            .where(
                AgentRun.project_id == watch.project_id,
                AgentRun.version_number == watch.version_number,
                AgentRun.created_at >= watch.started_at,
                or_(AgentRun.failed.is_(True), AgentRun.run_id.in_(downs)),
                the_owners_run(watch.owner_id),
            )
            .order_by(AgentRun.created_at.desc())
            .limit(BAD_RUNS_KEPT)
        )
    )


async def _agent_run_text(app: Any, src: Any, run_id: str) -> dict[str, Any]:
    try:
        status, data = await activity._read(app, src, f"/v1/runs/{run_id}", {"allUsers": "true"})
    except activity._Unreadable:
        return {}
    run = (
        activity.clean_run(data, activity.DETAIL_FIELD_MAX, detail=True) if status == 200 else None
    )
    if run is None or run["id"] != run_id or activity._leaks(src, run):
        return {}
    error = None if is_limit_refusal(run["error"]) else run["error"]  # not the agent's fault
    return {"input": run["input"], "output": run["output"] or error}


async def _job_text(app: Any, project_id: str, owner_id: str, job_id: str) -> dict[str, Any]:
    try:
        found = await employee_feedback.read_job(app, project_id, owner_id, job_id)
        if found is not None:
            return {"input": found["input"], "output": found["output"], "history": found["history"]}
        return {}
    except employee_feedback.NotFinished:
        pass
    except (ConnectionsError, ValueError):
        return {}
    async with app.state.sessionmaker() as db:  # an errored job: its request, and why it ended
        job = await db.get(AssistantJob, job_id)
        await db.commit()
    if job is None:
        return {}
    try:
        first = unseal(job.input_json, app.state.settings) or []
    except (ConnectionsError, ValueError):
        first = []
    users = [m for m in first if isinstance(m, dict) and m.get("role") == "user"]
    request = employee_feedback._text(users[-1].get("content")) if users else ""
    error = None if is_limit_refusal(job.error) else job.error  # not the agent's fault
    return {"input": request or None, "output": error}


async def _bad_contents(
    app: Any, project_id: str, owner_id: str, employee: bool, run_ids: list[str]
) -> dict[str, dict[str, Any]]:
    """What each bad run was asked and answered (read before the rollback redeploys the
    agent); a run that can't be read keeps empty text."""
    out: dict[str, dict[str, Any]] = {}
    src = None if employee else await activity.deployed_source(app, project_id)
    for run_id in run_ids:
        if employee:
            found = await _job_text(app, project_id, owner_id, run_id)
        elif src is not None:
            found = await _agent_run_text(app, src, run_id)
        else:
            found = {}
        out[run_id] = {
            "correction": None,
            "input": found.get("input"),
            "output": found.get("output"),
            "history": found.get("history") or [],
            "userId": None,
        }
    return out


async def _keep_bad_runs(
    app: Any, db: AsyncSession, watch: ReleaseWatch, contents: dict[str, dict[str, Any]]
) -> None:
    """The bad runs, as thumbs-down items for the owner to look at (never sorted)."""
    project = await db.get(Project, watch.project_id, with_for_update=True)
    if project is None:
        return
    for run_id, content in contents.items():
        if not await feedback_store.make_room(db, project.id):
            break
        try:
            sealed = feedback_store.seal_content(content, app.state.settings)
        except ConnectionsError:
            log.warning("rollback runs of %s not kept: no key to seal them", project.id)
            return
        db.add(
            FeedbackItem(
                project_id=project.id,
                owner_id=project.owner_id,
                source="rollback",
                run_id=run_id,
                rating="down",
                content_ciphertext=sealed,
                version_number=watch.version_number,
            )
        )
        await db.flush()


async def close_watch(app: Any, watch_id: str, outcome: str) -> None:
    async with app.state.sessionmaker() as db:
        watch = await db.get(ReleaseWatch, watch_id, with_for_update=True)
        if watch is not None and watch.stage != "closed":
            watch.stage, watch.outcome, watch.closed_at = "closed", outcome, datetime.now(UTC)
        await db.commit()


async def rollback(
    app: Any,
    watch_id: str,
    reason_key: str,
    *,
    outcome: str = "rolled_back",
    sentence: str | None = None,
) -> None:
    """Undo the watched release: back to the version before it (see the module). `outcome`
    `canary_failed` (with its own `sentence`) for an AI employee's canary."""
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as db:
        watch = await db.get(ReleaseWatch, watch_id, with_for_update=True)
        if watch is None or watch.stage == "closed" or watch.previous_number is None:
            await db.commit()
            return
        pid, owner_id = watch.project_id, watch.owner_id
        n, p = watch.version_number, watch.previous_number
        current = await versions_store.current_version(db, pid)
        if current is None or current.number != n:  # the owner moved it: never undo that
            watch.stage, watch.outcome, watch.closed_at = "closed", "replaced", now
            await db.commit()
            return
        sentence = sentence or reason_sentence(reason_key, n, p)
        employee = (
            await db.scalar(select(Employee.id).where(Employee.project_id == pid)) is not None
        )
        target_build = await db.scalar(
            select(AgentVersion.build_id).where(
                AgentVersion.project_id == pid, AgentVersion.number == p
            )
        )
        runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        deployed = runtime is not None and runtime.deployed_status == "running"
        bad = await _bad_runs(db, watch)
        await db.commit()
    contents = await _bad_contents(app, pid, owner_id, employee, bad)
    failed = False
    try:
        await revert.revert_to(app, pid, p, "agent", sentence, expect_current=n)
    except revert.Refused as e:
        if e.busy:  # a build or deploy is going: the next tick tries again
            log.info("rollback of %s waits: %s", pid, e.detail)
            return
        if e.moved:  # the owner moved the agent while this ran: their move stands
            await close_watch(app, watch_id, "replaced")
            return
        log.warning("rollback of %s refused: %s", pid, e.detail)
        failed = True
    except Exception:
        log.exception("rollback of %s failed", pid)
        failed = True
    if not failed and deployed and not employee:
        await deploy.settle(app, pid)
        async with app.state.sessionmaker() as db:
            runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
            await db.commit()
        failed = (
            runtime is None
            or runtime.deployed_status != "running"
            or runtime.deployed_build_id != target_build
        )
    async with app.state.sessionmaker() as db:
        watch = await db.get(ReleaseWatch, watch_id, with_for_update=True)
        if watch is None or watch.stage == "closed":
            await db.commit()
            return
        name = await _name(db, pid)
        await _keep_bad_runs(app, db, watch, contents)
        await autonomy_store.demote(db, pid, now, settings=app.state.settings)
        watch.stage, watch.closed_at = "closed", now
        watch.state = {**(watch.state or {}), "reason": reason_key}
        if failed:
            watch.outcome = "rollback_failed"
            await _notice(
                app,
                db,
                watch,
                "rollback_failed",
                ROLLBACK_FAILED_TITLE.format(name=name),
                ROLLBACK_FAILED_BODY.format(name=name, p=p, sentence=sentence.rstrip(".")),
                True,
            )
        else:
            watch.outcome = outcome
            kind = "canary_failed" if outcome == "canary_failed" else "rolled_back"
            await _notice(
                app,
                db,
                watch,
                kind,
                ROLLED_BACK_TITLE.format(name=name, p=p),
                ROLLED_BACK_BODY.format(name=name, p=p, sentence=sentence, kept=BAD_RUNS_KEPT),
                True,
            )
        await db.commit()
