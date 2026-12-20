"""Who an agent may hand work to (its members), and an employee's Can ask list.

Members are the owner's own AI employees and deployed chat or io agents. Never task agents,
drafts, the Assistant, or another owner's (or a shared-in) agent. Delegate may ask any of
them; an employee may ask only the ones on its Can ask list. A member that isn't ready is
listed (`ready` False) and refuses at call time.

A lead shared with a person brings its list (`in_run`): in their run of it the members are
the lead owner's, on the lead's list, and only AI employees (a deployed agent runs on its
owner's account). Their own Delegate and their own lists never reach someone else's agents.
"""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import PrdVersion, Project
from zerolag.employees.models import Employee
from zerolag.employees.names import employee_name
from zerolag.handoffs.chain import MAX_CAN_ASK
from zerolag.handoffs.models import CanAsk
from zerolag.runtime.agents import current_build, plan_of
from zerolag.runtime.models import AgentRuntime

NOT_FOUND_EMPLOYEE = "That AI employee wasn't found."
TOO_MANY_MEMBERS = f"An AI employee can ask at most {MAX_CAN_ASK} others."
ITSELF = "An AI employee can't ask itself."
TASK_AGENT = "Long-running task agents can't be asked yet."
NOT_FOUND = "That agent wasn't found."
DUPLICATE = "Each agent can be listed once."

_NOT_DEPLOYED = ("none", "stopped")


class CanAskError(Exception):
    """A refusal with a plain sentence for the person; `status` is the HTTP status it maps to."""

    def __init__(self, sentence: str, status: int = 400) -> None:
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


@dataclass(frozen=True)
class Member:
    project_id: str
    name: str
    kind: Literal["employee", "agent"]
    job: str  # the plan's one-line job
    ready: bool  # an active employee, or a deployed chat or io agent


async def _employee_member(db: AsyncSession, employee: Employee, title: str) -> Member:
    data = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == employee.project_id,
            PrdVersion.version == employee.prd_version,
        )
    )
    return Member(
        employee.project_id,
        await employee_name(db, employee) or title,
        "employee",
        str((data if isinstance(data, dict) else {}).get("job") or ""),
        employee.status == "active",
    )


async def _agent_member(db: AsyncSession, project: Project) -> Member | None:
    """The project as a chat or io agent; None for a draft, a task agent or anything else."""
    build = await current_build(db, project.id)
    if build is None:
        return None
    plan = await plan_of(db, build)
    if plan.get("template") not in ("chat", "io"):
        return None
    status = await db.scalar(
        select(AgentRuntime.deployed_status).where(AgentRuntime.project_id == project.id)
    )
    return Member(
        project.id,
        str(plan.get("name") or project.title),
        "agent",
        str(plan.get("job") or ""),
        (status or "none") not in _NOT_DEPLOYED,
    )


async def _member_from(db: AsyncSession, project: Project) -> Member | None:
    """The (already loaded, owner-visible) project as a member, or None when it can't be one."""
    employee = await db.scalar(select(Employee).where(Employee.project_id == project.id))
    if employee is not None:
        return await _employee_member(db, employee, project.title)
    return await _agent_member(db, project)


async def _member_of(db: AsyncSession, owner_id: str, project_id: str) -> Member | None:
    """The owner's project as a member, or None when it can't be one."""
    project = await db.scalar(
        select(Project).where(
            Project.id == project_id, Project.owner_id == owner_id, Project.owner_visible()
        )
    )
    return None if project is None else await _member_from(db, project)


async def _all_members(db: AsyncSession, owner_id: str, exclude: str | None = None) -> list[Member]:
    rows = await db.scalars(
        select(Project)
        .where(Project.owner_id == owner_id, Project.owner_visible())
        .order_by(Project.created_at, Project.id)
    )
    found: list[Member] = []
    for project in rows:
        if project.id == exclude:
            continue
        member = await _member_from(db, project)
        if member is not None:
            found.append(member)
    return found


async def members_for(db: AsyncSession, owner_id: str, caller_agent_id: str | None) -> list[Member]:
    """Who the caller may ask. `None` is Delegate: every member. An employee: its Can ask list
    in order, minus anyone no longer the owner's or no longer a member."""
    if caller_agent_id is None:
        return await _all_members(db, owner_id)
    ids = await db.scalars(
        select(CanAsk.member_project_id)
        .where(CanAsk.employee_project_id == caller_agent_id, CanAsk.owner_id == owner_id)
        .order_by(CanAsk.position)
    )
    listed = [await _member_of(db, owner_id, pid) for pid in ids]
    return [m for m in listed if m is not None and m.project_id != caller_agent_id]


async def in_run(
    db: AsyncSession, person_id: str, caller_agent_id: str | None
) -> tuple[str, list[Member]]:
    """Who a job of `person_id` may ask, and whose agents they are. Delegate and the person's
    own employees: `members_for` as the person. A lead shared with them: the lead's list in its
    owner's projects, AI employees only; nobody once the share is gone. Anyone else's agent
    (a member run as them through a lead) asks nobody."""
    if caller_agent_id is None:
        return person_id, await members_for(db, person_id, None)
    lead = await db.get(Project, caller_agent_id)
    if lead is None or lead.owner_id == person_id:
        return person_id, await members_for(db, person_id, caller_agent_id)
    from zerolag.employees.who import shared_level

    if await shared_level(db, person_id, lead) is None:
        return lead.owner_id, []
    listed = await members_for(db, lead.owner_id, caller_agent_id)
    return lead.owner_id, [m for m in listed if m.kind == "employee"]


async def owned_employee_project(db: AsyncSession, owner_id: str, project_id: str) -> Employee:
    employee = await db.scalar(
        select(Employee).where(Employee.project_id == project_id, Employee.owner_id == owner_id)
    )
    if employee is None:
        raise CanAskError(NOT_FOUND_EMPLOYEE, 404)
    return employee


async def options_for(db: AsyncSession, owner_id: str, employee_project_id: str) -> list[Member]:
    """Every owned agent that could be on the employee's list."""
    await owned_employee_project(db, owner_id, employee_project_id)
    return await _all_members(db, owner_id, exclude=employee_project_id)


async def set_can_ask(
    db: AsyncSession, owner_id: str, employee_project_id: str, member_ids: list[str]
) -> list[Member]:
    """Replaces the employee's Can ask list. The caller commits."""
    await owned_employee_project(db, owner_id, employee_project_id)
    if len(member_ids) > MAX_CAN_ASK:
        raise CanAskError(TOO_MANY_MEMBERS)
    if len(set(member_ids)) != len(member_ids):
        raise CanAskError(DUPLICATE)
    if employee_project_id in member_ids:
        raise CanAskError(ITSELF)
    for pid in member_ids:
        if await _member_of(db, owner_id, pid) is None:
            task = await db.scalar(
                select(Project.id).where(
                    Project.id == pid, Project.owner_id == owner_id, Project.owner_visible()
                )
            )
            if task is not None and await _is_task_agent(db, pid):
                raise CanAskError(TASK_AGENT)
            raise CanAskError(NOT_FOUND)
    await db.execute(delete(CanAsk).where(CanAsk.employee_project_id == employee_project_id))
    db.add_all(
        CanAsk(
            employee_project_id=employee_project_id,
            member_project_id=pid,
            owner_id=owner_id,
            position=n,
        )
        for n, pid in enumerate(member_ids)
    )
    await db.flush()
    return await members_for(db, owner_id, employee_project_id)


async def _is_task_agent(db: AsyncSession, project_id: str) -> bool:
    build = await current_build(db, project_id)
    return build is not None and (await plan_of(db, build)).get("template") == "task"


async def name_of(db: AsyncSession, owner_id: str, agent_id: str) -> str:
    """An agent's name as people see it: "Delegate", an employee's or an agent's name. For
    `owner_id`'s own agents, and ones they reach (shared with them, or a shared lead's member);
    "An agent" for anything else."""
    from zerolag.assistant.identity import KIND as ASSISTANT_KIND
    from zerolag.employees.who import reaches

    project = await db.scalar(select(Project).where(Project.id == agent_id))
    if project is None or not await reaches(db, owner_id, project):
        return "An agent"
    if project.kind == ASSISTANT_KIND:
        return "Delegate"
    member = await _member_from(db, project)
    return member.name if member is not None else project.title
