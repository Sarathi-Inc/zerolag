"""Whose an AI employee's run is: the person using it, and the agent's owner.

A job runs as the person (`job.owner_id`): their apps, memory, approvals, standing
permissions, slots and cost. The plan, current version, app permissions, the agent's own
knowledge and its pinned skills are the agent's, kept by its owner. The owner is the person
for their own AI employee; anyone else reaches it only through a use share (`orgs.access`).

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

Access = Literal["owner", "use", "edit"]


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


async def usable_projects(db: AsyncSession, person: User, ids: set[str]) -> list[Project]:
    """Of these projects, the ones `person` owns (Delegate's included) or may use through a
    share now: what their approvals, standing permissions and memories may name."""
    if not ids:
        return []
    rows = (await db.scalars(select(Project).where(Project.id.in_(ids)))).all()
    return [
        p for p in rows if p.owner_id == person.id or await shared_level(db, person, p) is not None
    ]


async def may_use(db: AsyncSession, person: User, project_id: str) -> Project | None:
    """The project when `person` owns it or may use it through a share now, else None."""
    found = await usable_projects(db, person, {project_id})
    return found[0] if found else None
