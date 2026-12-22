"""Run collection (Level 8): every run of a deployed agent and every finished job of an AI
employee becomes one `agent_runs` row, with the version that served it.

- A deployed chat or io agent is read through `GET /v1/runs` (every user's runs, newest first,
  at most `MAX_PAGES` pages of `PAGE_LIMIT`). What it sends is checked by
  `activity.clean_run`; a junk entry is skipped, and an unreachable or unreadable agent is
  skipped this tick (its mark stays, so the next tick reads the same runs again).
- An AI employee's finished jobs (`done`, `error`, `stopped`) are read from Zerolag's own tables.
- A declined action counts for one job: the one that started last of those running when it
  was declined (`refused_in`).
- More runs than one tick reads (`MAX_PAGES` pages, or `JOBS_MAX` jobs) logs one warning naming
  the agent: a deployed agent's older runs past that are not counted; an AI employee's are read
  on the next tick.
- The mark (`agent_autonomy.runs_mark`, "<UTC time>|<id>") says where the last read ended.
  Each read goes back `OVERLAP` before it, and rows are inserted with `on conflict do
  nothing`, so a run is counted once however often it is read. The mark only moves forward.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread, on_helper_thread
from zerolag.autonomy import history
from zerolag.autonomy.models import AgentAutonomy, AgentRun
from zerolag.builder.models import Project
from zerolag.connections.models import Approval
from zerolag.employees.models import Employee
from zerolag.feedback.models import FeedbackItem
from zerolag.proxy.limits import is_limit_refusal
from zerolag.proxy.metering import Usage, cost_usd
from zerolag.runtime import activity
from zerolag.versions import cases as saved

log = logging.getLogger(__name__)

PAGE_LIMIT = 100
MAX_PAGES = 5
OVERLAP = timedelta(seconds=10)  # a run written a moment late still lands after the mark
JOBS_MAX = 500  # an AI employee's finished jobs taken per tick
FINISHED = ("done", "error", "stopped")


@dataclass
class Stats:
    runs: int = 0
    failed: int = 0
    thumbs_down: int = 0
    tool_errors: int = 0
    refused: int = 0
    mean_cost: float | None = None


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _when(text: Any) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        return _utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def _mark(at: datetime, run_id: str) -> str:
    return f"{_utc(at).astimezone(UTC).isoformat()}|{run_id}"


def _mark_key(mark: str | None) -> tuple[datetime, str] | None:
    if not mark:
        return None
    at, _, rid = mark.partition("|")
    when = _when(at)
    return (when, rid) if when is not None else None


def _later(a: str | None, b: str | None) -> str | None:
    """The later of two marks (by time, then id); a mark that can't be read loses."""
    ka, kb = _mark_key(a), _mark_key(b)
    if ka is None:
        return b if kb is not None else a
    if kb is None:
        return a
    return a if ka >= kb else b


def _run_cost(app: Any, run: dict[str, Any]) -> float | None:
    """The catalog price of the run's tokens plus its tools' cost; None for a model the catalog
    doesn't know."""
    model = app.state.catalog.get(run["model"]) if isinstance(run.get("model"), str) else None
    if model is None:
        return None
    tokens = cost_usd(model, Usage(run["inputTokens"] or 0, run["outputTokens"] or 0))
    tools = sum((c["costUsd"] or 0.0) for c in run["toolCalls"])
    return float(tokens) + tools


async def _insert(db: AsyncSession, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    added = await db.scalars(
        insert(AgentRun)
        .values(rows)
        .on_conflict_do_nothing(index_elements=[AgentRun.project_id, AgentRun.run_id])
        .returning(AgentRun.run_id)
    )
    return len(list(added))


async def _move_mark(db: AsyncSession, project_id: str, owner_id: str, mark: str | None) -> None:
    if mark is None:
        return
    await db.execute(
        insert(AgentAutonomy)
        .values(project_id=project_id, owner_id=owner_id)
        .on_conflict_do_nothing(index_elements=[AgentAutonomy.project_id])
    )
    row = await db.scalar(
        select(AgentAutonomy).where(AgentAutonomy.project_id == project_id).with_for_update()
    )
    assert row is not None
    row.runs_mark = _later(row.runs_mark, mark)


def the_owners_run(owner_id: str) -> Any:
    """An `AgentRun` filter: not another person's job on the owner's shared AI employee. Such
    a run's numbers count in the agent's health; its id and contents stay that person's, so
    the owner's kept bad runs and items never name it."""
    return ~exists().where(AssistantJob.id == AgentRun.run_id, AssistantJob.owner_id != owner_id)


async def refused_in(db: AsyncSession, job: AssistantJob) -> int:
    """The agent's actions declined while `job` ran that belong to it: of the agent's jobs
    running when an action was declined, the one that started last (a job still running
    counts as running). Collaborators' helper jobs and their declined cards are left out, and
    on a shared AI employee only the job's own person's cards and jobs are weighed."""
    started = _utc(job.created_at)
    ended = _utc(job.ended_at) if job.ended_at is not None else None
    later = aliased(AssistantJob)
    newer_running = (
        select(later.id)
        .where(
            later.agent_id == job.agent_id,
            later.owner_id == job.owner_id,  # the same person's jobs only (a shared employee)
            later.id != job.id,
            or_(
                later.created_at > job.created_at,
                and_(later.created_at == job.created_at, later.id > job.id),
            ),
            later.created_at <= Approval.decided_at,
            or_(later.ended_at.is_(None), later.ended_at >= Approval.decided_at),
            # a collaborator's test running meanwhile isn't one of the agent's own jobs
            ~exists().where(
                AssistantThread.id == later.thread_id, AssistantThread.helper_user_id.is_not(None)
            ),
        )
        .exists()
    )
    where = [
        Approval.agent_id == job.agent_id,
        Approval.owner_id == job.owner_id,  # a card is its person's: not another's job's
        Approval.status == "rejected",
        Approval.requested_by.is_(None),  # a declined helper card isn't the agent's own
        Approval.decided_at >= started,
        ~newer_running,
    ]
    if ended is not None:
        where.append(Approval.decided_at <= ended)
    return int(await db.scalar(select(func.count()).select_from(Approval).where(*where)) or 0)


async def _read_runs(
    app: Any, src: Any, since: datetime | None, project_id: str
) -> list[dict[str, Any]]:
    """The agent's runs newest first, down to `since` (or `MAX_PAGES` pages). Raises
    `activity._Unreadable`. More runs than that logs one warning."""
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    for page in range(MAX_PAGES):
        params = {
            "limit": str(PAGE_LIMIT),
            "allUsers": "true",
            **({"cursor": cursor} if cursor else {}),
        }
        status, data = await activity._read(app, src, "/v1/runs", params)
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("runs"), list):
            raise activity._Unreadable
        done = False
        for raw in data["runs"][:PAGE_LIMIT]:
            run = activity.clean_run(raw, activity.LIST_FIELD_MAX)
            if run is None or (at := _when(run["createdAt"])) is None:
                continue  # junk: no usable id or time
            if since is not None and at < since:
                done = True  # older than the mark (less the overlap): read before
                continue
            run["_at"] = at
            out.append(run)
        cursor = activity._cursor(data.get("next_cursor"))
        if done or cursor is None:
            break
        if page == MAX_PAGES - 1:
            log.warning(
                "agent %s ran more than %d times since the last tick; older runs were not counted",
                project_id,
                MAX_PAGES * PAGE_LIMIT,
            )
    return out


async def _collect_agent(app: Any, project_id: str, owner_id: str, mark: str | None) -> int:
    src = await activity.deployed_source(app, project_id)
    if src is None:
        return 0
    key = _mark_key(mark)
    try:
        runs = await _read_runs(app, src, key[0] - OVERLAP if key else None, project_id)
    except activity._Unreadable:
        log.warning("runs of %s couldn't be read; skipped this tick", project_id)
        return 0
    if activity._leaks(src, [r["id"] for r in runs]):
        return 0
    async with app.state.sessionmaker() as db:
        rows = []
        newest: str | None = None
        for run in runs:
            at = run["_at"]
            latency = run["latencyMs"]
            rows.append(
                {
                    "project_id": project_id,
                    "run_id": run["id"],
                    "version_number": await history.version_at(db, project_id, at),
                    "created_at": at,
                    "failed": run["status"] != "succeeded"
                    and not is_limit_refusal(run.get("error")),
                    "tool_errors": sum(1 for c in run["toolCalls"] if c["ok"] is False),
                    "refused": 0,
                    "cost_usd": _run_cost(app, run),
                    "seconds": latency / 1000 if latency is not None else None,
                }
            )
            newest = _later(newest, _mark(at, run["id"]))
        added = await _insert(db, rows)
        await _move_mark(db, project_id, owner_id, newest)
        await db.commit()
    return added


async def _collect_employee(app: Any, project_id: str, owner_id: str, mark: str | None) -> int:
    key = _mark_key(mark)
    async with app.state.sessionmaker() as db:
        q = select(AssistantJob).where(
            AssistantJob.agent_id == project_id,
            AssistantJob.status.in_(FINISHED),
            AssistantJob.ended_at.is_not(None),
            ~on_helper_thread(),  # a collaborator's tests aren't real traffic
        )
        if key is not None:
            q = q.where(AssistantJob.ended_at >= key[0] - OVERLAP)
        jobs = list(
            await db.scalars(q.order_by(AssistantJob.ended_at, AssistantJob.id).limit(JOBS_MAX + 1))
        )
        if len(jobs) > JOBS_MAX:
            jobs = jobs[:JOBS_MAX]
            log.warning(
                "agent %s finished more than %d jobs since the last tick; the rest are read "
                "next tick",
                project_id,
                JOBS_MAX,
            )
        rows = []
        newest: str | None = None
        for job in jobs:
            ended = _utc(job.ended_at)  # type: ignore[arg-type]
            started = _utc(job.created_at)
            unknown = await db.scalar(
                select(func.count())
                .select_from(AssistantStep)
                .where(
                    AssistantStep.job_id == job.id,
                    AssistantStep.kind == "tool",
                    AssistantStep.status == "unknown",
                )
            )
            refused = await refused_in(db, job)
            rows.append(
                {
                    "project_id": project_id,
                    "run_id": job.id,
                    "version_number": job.version_number
                    or await history.version_at(db, project_id, started),
                    "created_at": started,
                    "failed": job.status == "error" and not is_limit_refusal(job.error),
                    "tool_errors": unknown or 0,
                    "refused": refused or 0,
                    "cost_usd": float(job.spent_usd or Decimal(0)),
                    "seconds": job.active_seconds,
                }
            )
            newest = _later(newest, _mark(ended, job.id))
        added = await _insert(db, rows)
        await _move_mark(db, project_id, owner_id, newest)
        await db.commit()
    return added


async def is_read(db: AsyncSession, project_id: str) -> bool:
    """Whether `collect` reads this agent's runs: an AI employee, or a chat or io agent. A
    long-running (`task`) agent's runs aren't read, so it's never watched."""
    if await db.scalar(select(Employee.id).where(Employee.project_id == project_id)):
        return True
    return (await saved.plan_data(db, project_id)).get("template") in saved.AGENT_TEMPLATES


async def collect(app: Any, project_id: str, now: datetime) -> int:
    """Collect the agent's new runs; returns how many rows were added. 0 for an agent that
    isn't a deployed chat or io agent or an AI employee, or can't be read this tick."""
    async with app.state.sessionmaker() as db:
        owner_id = await db.scalar(select(Project.owner_id).where(Project.id == project_id))
        if owner_id is None:
            return 0
        employee = await db.scalar(select(Employee.id).where(Employee.project_id == project_id))
        template = (await saved.plan_data(db, project_id)).get("template")
        mark = await db.scalar(
            select(AgentAutonomy.runs_mark).where(AgentAutonomy.project_id == project_id)
        )
        await db.commit()  # no connection held while the agent answers
    if employee is not None:
        return await _collect_employee(app, project_id, owner_id, mark)
    if template in saved.AGENT_TEMPLATES:
        return await _collect_agent(app, project_id, owner_id, mark)
    return 0


async def window_stats(
    db: AsyncSession,
    project_id: str,
    version_number: int,
    since: datetime | None,
    until: datetime | None,
) -> Stats:
    """The runs of `version_number` that started in [since, until): counts, the owner's and
    callers' thumbs-down on them (runs rated down; a lead's send-backs are left out), and the
    mean cost of those with a known cost."""
    where = [AgentRun.project_id == project_id, AgentRun.version_number == version_number]
    if since is not None:
        where.append(AgentRun.created_at >= since)
    if until is not None:
        where.append(AgentRun.created_at < until)
    row = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(AgentRun.failed.is_(True)),
                func.coalesce(func.sum(AgentRun.tool_errors), 0),
                func.coalesce(func.sum(AgentRun.refused), 0),
                func.avg(AgentRun.cost_usd),
            ).where(*where)
        )
    ).one()
    downs = await db.scalar(  # runs rated down, however many items each has
        select(func.count(func.distinct(FeedbackItem.run_id)))
        .select_from(FeedbackItem)
        .join(
            AgentRun,
            and_(
                AgentRun.project_id == FeedbackItem.project_id,
                AgentRun.run_id == FeedbackItem.run_id,
            ),
        )
        .where(
            *where,
            FeedbackItem.rating == "down",
            # a lead's send-backs feed improvements, never a rollback or drift verdict:
            # older baselines have none, so a lead's normal send-backs would look like a drop
            FeedbackItem.source.in_(("owner", "editor", "caller")),
        )
    )
    return Stats(
        runs=int(row[0]),
        failed=int(row[1]),
        thumbs_down=int(downs or 0),
        tool_errors=int(row[2]),
        refused=int(row[3]),
        mean_cost=float(row[4]) if row[4] is not None else None,
    )
