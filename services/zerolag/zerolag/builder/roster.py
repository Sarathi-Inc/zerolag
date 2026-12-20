"""The Agents list's numbers for each project: its job line, live version, saved tests, runs
this week and whether it needs the person.

One grouped query per field, each scoped to the owner, so the list costs the same however
many agents there are. A field is left out for a project that has nothing to show (no plan,
no version, no finished test run).
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.models import AssistantJob, AssistantThread, on_helper_thread
from zerolag.builder.models import PrdVersion, Project
from zerolag.connections.models import Approval
from zerolag.employees.models import Employee
from zerolag.improve.models import Improvement
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken
from zerolag.runtime.models import AgentRuntime
from zerolag.versions.models import AgentVersion, CaseRun


def week_start(tz_name: str | None, now: datetime) -> datetime:
    """This week's Monday 00:00 in the person's zone, UTC if unset or unknown (also the week
    Home's week card counts). It stays aware in that zone, so `.date()` is the person's local
    date; aware arithmetic keeps wall time, so a DST change in between still lands on 00:00."""
    try:
        zone: Any = ZoneInfo(tz_name) if tz_name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        zone = UTC
    today = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=today.weekday())


async def _jobs(db: AsyncSession, owner_id: str, ids: list[str]) -> dict[str, str]:
    """Each project's latest plan's one-line job."""
    rows = await db.execute(
        select(PrdVersion.project_id, PrdVersion.data)
        .where(PrdVersion.owner_id == owner_id, PrdVersion.project_id.in_(ids))
        .ext(distinct_on(PrdVersion.project_id))
        .order_by(PrdVersion.project_id, PrdVersion.version.desc())
    )
    out: dict[str, str] = {}
    for pid, data in rows.all():
        job = (data or {}).get("job") if isinstance(data, dict) else None
        if isinstance(job, str) and job.strip():
            out[pid] = job.strip()
    return out


async def _versions(db: AsyncSession, owner_id: str, ids: list[str]) -> dict[str, int]:
    """The live version's number: the pinned (gone back to) one, else the latest."""
    latest = (
        select(AgentVersion.project_id, func.max(AgentVersion.number).label("n"))
        .where(AgentVersion.owner_id == owner_id, AgentVersion.project_id.in_(ids))
        .group_by(AgentVersion.project_id)
        .subquery()
    )
    pinned = AgentVersion.__table__.alias("pinned")
    rows = await db.execute(
        select(Project.id, func.coalesce(pinned.c.number, latest.c.n))
        .join(latest, latest.c.project_id == Project.id)
        .outerjoin(pinned, pinned.c.id == Project.current_version_id)
        .where(Project.owner_id == owner_id, Project.id.in_(ids))
    )
    return {pid: int(n) for pid, n in rows.all() if n is not None}


async def _tests(db: AsyncSession, owner_id: str, ids: list[str]) -> dict[str, tuple[int, int]]:
    """Saved tests from each project's latest finished run, as Home's week card counts them."""
    rows = await db.execute(
        select(CaseRun.project_id, CaseRun.passed, CaseRun.total)
        .where(
            CaseRun.owner_id == owner_id,
            CaseRun.project_id.in_(ids),
            CaseRun.status == "done",
        )
        .ext(distinct_on(CaseRun.project_id))
        .order_by(CaseRun.project_id, CaseRun.created_at.desc())
    )
    return {pid: (int(passed), int(total)) for pid, passed, total in rows.all()}


async def _jobs_done(
    db: AsyncSession, owner_id: str, ids: list[str], since: datetime
) -> dict[str, int]:
    """AI employees' finished jobs since `since` (as Home's week card counts them)."""
    rows = await db.execute(
        select(AssistantJob.agent_id, func.count())
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(
            AssistantJob.owner_id == owner_id,
            Employee.owner_id == owner_id,
            AssistantJob.agent_id.in_(ids),
            AssistantJob.status == "done",
            AssistantJob.ended_at >= since,
            ~on_helper_thread(),  # as Home's week card: collaborators' tests left out
        )
        .group_by(AssistantJob.agent_id)
    )
    return {pid: int(n) for pid, n in rows.all()}


async def helper_runs(
    db: AsyncSession, user_id: str, ids: list[str], since: datetime
) -> dict[str, int]:
    """A collaborator's own finished test jobs (on their helper threads) since `since`: what
    the shared list counts for them instead of the owner's work."""
    if not ids:
        return {}
    rows = await db.execute(
        select(AssistantJob.agent_id, func.count())
        .join(AssistantThread, AssistantThread.id == AssistantJob.thread_id)
        .where(
            AssistantThread.helper_user_id == user_id,
            AssistantJob.agent_id.in_(ids),
            AssistantJob.status == "done",
            AssistantJob.ended_at >= since,
        )
        .group_by(AssistantJob.agent_id)
    )
    return {pid: int(n) for pid, n in rows.all()}


async def own_runs(
    db: AsyncSession, user_id: str, ids: list[str], since: datetime
) -> dict[str, int]:
    """A person's own finished jobs with agents shared with them (in their account) since
    `since`: what the shared list counts for them instead of the owner's work."""
    if not ids:
        return {}
    rows = await db.execute(
        select(AssistantJob.agent_id, func.count())
        .where(
            AssistantJob.owner_id == user_id,
            AssistantJob.agent_id.in_(ids),
            AssistantJob.status == "done",
            AssistantJob.ended_at >= since,
        )
        .group_by(AssistantJob.agent_id)
    )
    return {pid: int(n) for pid, n in rows.all()}


async def _calls(
    db: AsyncSession, owner_id: str, ids: list[str], since: datetime
) -> dict[str, int]:
    """Deployed agents' model calls through the gateway since `since` (its own token only:
    test sessions are not counted)."""
    rows = await db.execute(
        select(AgentRuntime.project_id, func.count())
        .select_from(UsageEvent)
        .join(ModelToken, ModelToken.id == UsageEvent.token_id)
        .join(AgentRuntime, AgentRuntime.id == UsageEvent.agent_id)
        .where(
            UsageEvent.owner_id == owner_id,
            AgentRuntime.owner_id == owner_id,
            AgentRuntime.project_id.in_(ids),
            ModelToken.purpose == "agent",
            UsageEvent.created_at >= since,
        )
        .group_by(AgentRuntime.project_id)
    )
    return {pid: int(n) for pid, n in rows.all()}


async def waiting_for_owner(
    db: AsyncSession, owner_id: str, ids: list[str] | None = None
) -> set[str]:
    """AI employees whose latest plan version is a collaborator's change, newer than the one
    it runs and not yet approved: only the owner can put it live (`approve_project`)."""
    latest = (
        select(
            PrdVersion.project_id,
            PrdVersion.version,
            PrdVersion.submitted_by,
            PrdVersion.approved_at,
        )
        .where(PrdVersion.owner_id == owner_id)
        .ext(distinct_on(PrdVersion.project_id))
        .order_by(PrdVersion.project_id, PrdVersion.version.desc())
    )
    if ids is not None:
        latest = latest.where(PrdVersion.project_id.in_(ids))
    plan = latest.subquery()
    rows = await db.scalars(
        select(plan.c.project_id)
        .join(Employee, Employee.project_id == plan.c.project_id)
        .where(
            Employee.owner_id == owner_id,
            plan.c.version > Employee.prd_version,
            plan.c.submitted_by == "collaborator",
            plan.c.approved_at.is_(None),
        )
    )
    return set(rows.all())


async def _needs_you(db: AsyncSession, owner_id: str, ids: list[str]) -> set[str]:
    """Waiting on the person: an approval to decide, an improvement to review, a
    collaborator's change to put live (`waiting_for_owner`), or (an AI employee) its latest
    job ended in an error. Home's team line counts the same."""
    asking = set(
        (
            await db.scalars(
                select(Approval.agent_id).where(
                    Approval.owner_id == owner_id,
                    Approval.status == "pending",
                    Approval.agent_id.in_(ids),
                )
            )
        ).all()
    )
    asking |= set(
        (
            await db.scalars(
                select(Improvement.project_id).where(
                    Improvement.owner_id == owner_id,
                    Improvement.status == "review",
                    Improvement.project_id.in_(ids),
                )
            )
        ).all()
    )
    latest = (
        select(AssistantJob.agent_id, AssistantJob.status)
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(
            AssistantJob.owner_id == owner_id,
            Employee.owner_id == owner_id,
            AssistantJob.agent_id.in_(ids),
            ~on_helper_thread(),  # a collaborator's failed test doesn't need the owner
        )
        .ext(distinct_on(AssistantJob.agent_id))
        .order_by(AssistantJob.agent_id, AssistantJob.created_at.desc())
        .subquery()
    )
    asking |= set(
        (await db.scalars(select(latest.c.agent_id).where(latest.c.status == "error"))).all()
    )
    asking |= await waiting_for_owner(db, owner_id, ids)
    return {pid for pid in asking if pid}


async def roster(
    db: AsyncSession, owner_id: str, ids: list[str], week_start: datetime
) -> dict[str, dict[str, Any]]:
    """The optional list fields per project id: `job`, `version`, `tests_passed`,
    `tests_total`, `runs_week` (an AI employee's finished jobs, a deployed agent's calls) and
    `needs_you`."""
    if not ids:
        return {}
    jobs = await _jobs(db, owner_id, ids)
    versions = await _versions(db, owner_id, ids)
    tests = await _tests(db, owner_id, ids)
    done = await _jobs_done(db, owner_id, ids, week_start)
    calls = await _calls(db, owner_id, ids, week_start)
    needs = await _needs_you(db, owner_id, ids)
    out: dict[str, dict[str, Any]] = {}
    for pid in ids:
        row: dict[str, Any] = {"runs_week": done.get(pid, 0) + calls.get(pid, 0)}
        if pid in jobs:
            row["job"] = jobs[pid]
        if pid in versions:
            row["version"] = versions[pid]
        if pid in tests:
            row["tests_passed"], row["tests_total"] = tests[pid]
        row["needs_you"] = pid in needs
        out[pid] = row
    return out
