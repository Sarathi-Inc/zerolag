"""/api/home: the Home briefing, read only.

What needs the person now, the team's status line, this week's numbers and the feed since
yesterday, all scoped to the signed-in owner. Session only, like the Assistant: a model token
never reads it. Weeks start Monday 00:00 and "yesterday" starts at 00:00 in the person's time
zone (UTC when it is unset or unknown). Nothing here writes.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from sqlalchemy import case, func, literal, select, union_all
from sqlalchemy.dialects.postgresql import distinct_on

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob
from zerolag.assistant.routes import session_only
from zerolag.builder.models import Project
from zerolag.connections.approvals import DECIDED
from zerolag.connections.models import Approval, Connection
from zerolag.employees.models import Employee
from zerolag.employees.routes import _busy_agents
from zerolag.improve.models import Improvement
from zerolag.memory.models import Memory
from zerolag.runtime.models import AgentRuntime
from zerolag.versions.models import AgentChange, CaseRun

FEED_SHOWN = 20
BROKEN = ("expired", "error")  # a connection that needs reconnecting
# An improvement that is or was a proposal. Its `finished_at` is when it reached review and
# approving leaves it alone; discarding rewrites it (and a failed run can be discarded), so
# discarded rows are left out rather than shown at the wrong time.
PROPOSED = ("review", "approved")

router = APIRouter(prefix="/api/home", tags=["home"], dependencies=[Depends(session_only)])
Owner = Annotated[User, Depends(current_user)]


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _bounds(tz_name: str | None, now: datetime) -> tuple[datetime, datetime]:
    """(this week's Monday 00:00, yesterday's 00:00) in the person's zone, UTC if unknown.

    Both stay aware in that zone, so `.date()` is the person's local date."""
    try:
        zone: Any = ZoneInfo(tz_name) if tz_name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        zone = UTC
    # Aware arithmetic keeps wall time, so a DST change in between still lands on 00:00.
    today = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=today.weekday()), today - timedelta(days=1)


async def _stopped(db: Db, owner: User) -> list[tuple[str, str]]:
    """(project id, name) of each employee whose latest job ended in an error, by name."""
    latest = (
        select(AssistantJob.agent_id, AssistantJob.status)
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(AssistantJob.owner_id == owner.id, Employee.owner_id == owner.id)
        .ext(distinct_on(AssistantJob.agent_id))
        .order_by(AssistantJob.agent_id, AssistantJob.created_at.desc())
        .subquery()
    )
    rows = await db.execute(
        select(latest.c.agent_id, Project.title)
        .join(Project, Project.id == latest.c.agent_id)
        .where(latest.c.status == "error")
        .order_by(Project.title, latest.c.agent_id)
    )
    return [(pid, title) for pid, title in rows.all()]


async def _needs(db: Db, owner: User, stopped: list[tuple[str, str]]) -> list[dict[str, Any]]:
    needs: list[dict[str, Any]] = []
    approvals = await db.scalar(
        select(func.count())
        .select_from(Approval)
        .where(Approval.owner_id == owner.id, Approval.status == "pending")
    )
    if approvals:
        needs.append(
            {"kind": "approvals", "count": approvals, "agent_id": None, "agent_name": None}
        )
    proposals = await db.execute(
        select(
            Improvement.project_id,
            Project.title,
            Improvement.candidate_passed,
            Improvement.candidate_total,
        )
        .join(Project, Project.id == Improvement.project_id)
        .where(Improvement.owner_id == owner.id, Improvement.status == "review")
        .ext(distinct_on(Improvement.project_id))
        .order_by(Improvement.project_id, Improvement.created_at.desc())
    )
    for pid, title, passed, total in proposals.all():
        needs.append(
            {
                "kind": "proposal",
                "count": 1,
                "agent_id": pid,
                "agent_name": title,
                "passed": passed,
                "total": total,
            }
        )
    broken = await db.execute(
        select(Connection.app, Connection.label)
        .where(Connection.owner_id == owner.id, Connection.status.in_(BROKEN))
        .order_by(Connection.updated_at.desc(), Connection.id)
    )
    for app, label in broken.all():
        needs.append({"kind": "connection", "count": 1, "app": app, "label": label})
    memories = await db.scalar(
        select(func.count())
        .select_from(Memory)
        .where(Memory.owner_id == owner.id, Memory.status == "waiting")
    )
    if memories:
        needs.append({"kind": "memories", "count": memories})
    for pid, title in stopped:
        needs.append({"kind": "stopped", "count": 1, "agent_id": pid, "agent_name": title})
    return needs


async def _team(db: Db, owner: User, stopped: list[tuple[str, str]]) -> dict[str, int]:
    employees = (
        await db.execute(
            select(Employee.project_id, Employee.status).where(Employee.owner_id == owner.id)
        )
    ).all()
    ids = {pid for pid, _ in employees}
    busy = await _busy_agents(db, owner)
    # An employee needs you when it asks for approval, has a proposal waiting or stopped.
    asking = set(
        (
            await db.scalars(
                select(Approval.agent_id).where(
                    Approval.owner_id == owner.id, Approval.status == "pending"
                )
            )
        ).all()
    ) | set(
        (
            await db.scalars(
                select(Improvement.project_id).where(
                    Improvement.owner_id == owner.id, Improvement.status == "review"
                )
            )
        ).all()
    )
    asking |= {pid for pid, _ in stopped}
    deployed = await db.scalar(
        select(func.count())
        .select_from(AgentRuntime)
        .where(AgentRuntime.owner_id == owner.id, AgentRuntime.deployed_status == "running")
    )
    return {
        "employees": len(employees),
        "working": len(ids & busy),
        "paused": sum(1 for _, status in employees if status == "paused"),
        "needs_you": len(ids & asking),
        "deployed": deployed or 0,
    }


async def _week(db: Db, owner: User, since: datetime) -> dict[str, Any]:
    # AI employees' finished jobs only (the Assistant's own turns are not "jobs"), joined
    # the way the feed joins them so the card and the feed agree.
    jobs_done = await db.scalar(
        select(func.count())
        .select_from(AssistantJob)
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(
            AssistantJob.owner_id == owner.id,
            Employee.owner_id == owner.id,
            AssistantJob.status == "done",
            AssistantJob.ended_at >= since,
        )
    )
    # Saved tests across live versions: each agent's latest finished run.
    latest = (
        select(CaseRun.passed, CaseRun.total)
        .where(CaseRun.owner_id == owner.id, CaseRun.status == "done")
        .ext(distinct_on(CaseRun.project_id))
        .order_by(CaseRun.project_id, CaseRun.created_at.desc())
        .subquery()
    )
    passed, total = (
        await db.execute(
            select(
                func.coalesce(func.sum(latest.c.passed), 0),
                func.coalesce(func.sum(latest.c.total), 0),
            )
        )
    ).one()
    changes = dict(
        (
            await db.execute(
                select(AgentChange.kind, func.count())
                .where(
                    AgentChange.owner_id == owner.id,
                    AgentChange.kind.in_(("version", "revert")),
                    AgentChange.created_at >= since,
                )
                .group_by(AgentChange.kind)
            )
        ).all()
    )
    return {
        "since": _iso(since),
        "since_date": since.date().isoformat(),
        "jobs_done": jobs_done or 0,
        "tests_passed": int(passed),
        "tests_total": int(total),
        "versions_approved": changes.get("version", 0),
        "reverts": changes.get("revert", 0),
    }


async def _feed(db: Db, owner: User, since: datetime) -> list[dict[str, Any]]:
    """Newest first: employee runs, proposals, versions and reverts, approvals decided."""
    events = union_all(
        select(
            AssistantJob.ended_at.label("at"),
            case((AssistantJob.status == "done", "job_done"), else_="job_error").label("kind"),
            AssistantJob.agent_id.label("agent_id"),
        )
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(
            AssistantJob.owner_id == owner.id,
            Employee.owner_id == owner.id,
            AssistantJob.status.in_(("done", "error")),
            AssistantJob.ended_at >= since,
        ),
        select(Improvement.finished_at, literal("proposal"), Improvement.project_id).where(
            Improvement.owner_id == owner.id,
            Improvement.status.in_(PROPOSED),
            Improvement.finished_at >= since,
        ),
        select(AgentChange.created_at, AgentChange.kind, AgentChange.project_id).where(
            AgentChange.owner_id == owner.id,
            AgentChange.kind.in_(("version", "revert")),
            AgentChange.created_at >= since,
        ),
        select(
            Approval.decided_at,
            case((Approval.status == "rejected", "approval_rejected"), else_="approval_approved"),
            Approval.agent_id,
        ).where(
            Approval.owner_id == owner.id,
            Approval.status.in_(DECIDED),
            Approval.decided_at >= since,
        ),
    ).subquery()
    rows = await db.execute(
        select(events.c.at, events.c.kind, events.c.agent_id, Project.title)
        .outerjoin(Project, (Project.id == events.c.agent_id) & (Project.owner_id == owner.id))
        .order_by(events.c.at.desc(), events.c.kind)
        .limit(FEED_SHOWN)
    )
    return [
        {"at": _iso(at), "kind": kind, "agent_id": agent_id, "agent_name": title}
        for at, kind, agent_id, title in rows.all()
    ]


@router.get("")
async def home(db: Db, owner: Owner) -> dict[str, Any]:
    week_start, yesterday = _bounds(owner.timezone, datetime.now(UTC))
    stopped = await _stopped(db, owner)
    return {
        "needs": await _needs(db, owner, stopped),
        "team": await _team(db, owner, stopped),
        "week": await _week(db, owner, week_start),
        "feed": await _feed(db, owner, yesterday),
    }
