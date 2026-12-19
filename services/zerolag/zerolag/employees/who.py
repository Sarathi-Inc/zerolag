"""Whose an AI employee's run is: the person using it, and the agent's owner.

A job runs as the person (`job.owner_id`): their apps, memory, approvals, standing
permissions, slots and cost. The plan, current version, app permissions, the agent's own
knowledge and its pinned skills are the agent's, kept by its owner. The owner is the person
for their own AI employee; anyone else reaches it only through a use share (`orgs.access`).

A shared lead brings its team: when a person runs a lead shared with them, the members on
the lead's Can ask list (the lead owner's own) work for them too, as them, but only as hand-offs
from a job of theirs on that lead (`team_hand_off`), never directly.

Collaborators keep helper mode in Level 10 plan 2a (their helper threads are owned by the
owner's account), so a collaborator without a share is not given a run of their own here."""

from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.orgs.access import can, same_organisation, share_level

SHARED_AWAY = "This AI employee isn't shared with you any more."
NOT_AVAILABLE = "That AI employee isn't available."  # the runtime's NO_EMPLOYEE

Access = Literal["owner", "use", "edit", "team"]


class SharedAway(LookupError):
    """The person used this AI employee through a share that is gone now."""


async def agent_owner_id(db: AsyncSession, project_id: str) -> str:
    """The owner of the agent (project). LookupError when there is none."""
    owner_id = await db.scalar(select(Project.owner_id).where(Project.id == project_id))
    if owner_id is None:
        raise LookupError("no such agent")
    return owner_id


async def shared_level(
    db: AsyncSession, person: User | str, project: Project
) -> Literal["use", "edit"] | None:
    """The share level through which `person` (not its owner) may use this agent now: never
    for a disabled person or owner, or a project that isn't an agent."""
    user = person if isinstance(person, User) else await db.get(User, person)
    if user is None or user.disabled_at is not None or project.kind != "agent":
        return None
    owner = await db.get(User, project.owner_id)
    if owner is None or owner.disabled_at is not None:
        return None
    if not await can(db, user, "use", "agent", project.owner_id, project.id):
        return None
    level = await share_level(db, user, "agent", project.owner_id, project.id)
    return level if level in ("use", "edit") else None  # a collaborator alone: helper mode


async def employee_for(
    db: AsyncSession, person: User | str, project_id: str
) -> tuple[Employee, Access]:
    """The AI employee on this project, and how `person` reaches it. LookupError without
    access; SharedAway when the person ran it before (a job of theirs on it), is still in the
    owner's organisation, and the share is gone."""
    person_id = person if isinstance(person, str) else person.id
    employee = await db.scalar(select(Employee).where(Employee.project_id == project_id))
    if employee is None:
        raise LookupError("no such employee")
    if employee.owner_id == person_id:
        return employee, "owner"
    project = await db.get(Project, project_id)
    if project is not None:
        level = await shared_level(db, person, project)
        if level is not None:
            return employee, level
    # Told only while still a colleague of the owner: someone removed from (or who left) the
    # organisation finds nothing, like anyone else.
    if await _used_before(db, person_id, project_id) and await same_organisation(
        db, person_id, employee.owner_id
    ):
        raise SharedAway(SHARED_AWAY)
    raise LookupError("no such employee for this person")


async def _used_before(db: AsyncSession, person_id: str, project_id: str) -> bool:
    """A job of theirs on it: only ever started while they had access."""
    job = await db.scalar(
        select(AssistantJob.id)
        .where(AssistantJob.owner_id == person_id, AssistantJob.agent_id == project_id)
        .limit(1)
    )
    return job is not None


async def shared_lead_of(db: AsyncSession, person: User | str, member: Project) -> Project | None:
    """A lead AI employee shared with `person` for use whose Can ask list names `member`, both
    kept by the same owner; None when the member isn't in reach through any shared lead."""
    from zerolag.handoffs.models import CanAsk

    leads = await db.scalars(
        select(Project)
        .join(CanAsk, CanAsk.employee_project_id == Project.id)
        .where(
            CanAsk.member_project_id == member.id,
            CanAsk.owner_id == member.owner_id,
            Project.owner_id == member.owner_id,
        )
        .order_by(Project.id)
    )
    for lead in leads:
        if await shared_level(db, person, lead) is not None:
            return lead
    return None


async def reaches(db: AsyncSession, person: User | str, project: Project) -> bool:
    """`person` owns the project, may use it through a share, or reaches it as a member of a
    lead shared with them. Read access only: starting a member is `team_hand_off`'s."""
    person_id = person if isinstance(person, str) else person.id
    if project.owner_id == person_id:
        return True
    if await shared_level(db, person, project) is not None:
        return True
    return await shared_lead_of(db, person, project) is not None


async def refusal(db: AsyncSession, person: User | str, project_id: str | None) -> str | None:
    """None while `person` may still act through this project (their own, Delegate's or any
    agent of theirs, one shared with them, or a shared lead's member: `reaches`); else what to
    tell them: SHARED_AWAY for a colleague whose share is gone, NOT_AVAILABLE otherwise (a
    former member). Checked again where a person's earlier work on it would carry on: a card
    approved, a waiting job resumed, an approved action run."""
    if project_id is None:
        return None
    person_id = person if isinstance(person, str) else person.id
    project = await db.get(Project, project_id)
    if project is None or project.owner_id == person_id or await reaches(db, person, project):
        return None
    try:
        await employee_for(db, person, project_id)
    except SharedAway:
        return SHARED_AWAY
    except LookupError:
        pass
    return NOT_AVAILABLE


async def team_hand_off(
    db: AsyncSession, person_id: str, member_id: str, handoff_id: str
) -> Employee | None:
    """The member AI employee when `handoff_id` is the person's own hand-off to it from a job
    of theirs on a lead shared with them (whose Can ask list names it, both the same owner's);
    None otherwise. The only way a person starts someone else's member."""
    from zerolag.handoffs.models import CanAsk, Handoff

    row = await db.get(Handoff, handoff_id)
    if (
        row is None
        or row.owner_id != person_id
        or row.callee_project_id != member_id
        or row.callee_kind != "employee"
    ):
        return None
    caller = await db.get(AssistantJob, row.caller_job_id)
    if caller is None or caller.owner_id != person_id or caller.agent_id != row.caller_agent_id:
        return None
    lead = await db.get(Project, row.caller_agent_id)
    employee = await db.scalar(select(Employee).where(Employee.project_id == member_id))
    if lead is None or employee is None or lead.owner_id != employee.owner_id:
        return None
    listed = await db.scalar(
        select(CanAsk.member_project_id).where(
            CanAsk.employee_project_id == lead.id,
            CanAsk.member_project_id == member_id,
            CanAsk.owner_id == lead.owner_id,
        )
    )
    if listed is None or await shared_level(db, person_id, lead) is None:
        return None
    return employee


async def usable_projects(db: AsyncSession, person: User, ids: set[str]) -> list[Project]:
    """Of these projects, the ones `person` owns (Delegate's included), may use through a
    share now, or reaches as a shared lead's member: what their approvals, standing
    permissions and memories may name."""
    if not ids:
        return []
    rows = (await db.scalars(select(Project).where(Project.id.in_(ids)))).all()
    return [p for p in rows if await reaches(db, person, p)]


async def may_use(db: AsyncSession, person: User, project_id: str) -> Project | None:
    """The project when `person` owns it or may use it through a share now, else None."""
    found = await usable_projects(db, person, {project_id})
    return found[0] if found else None
