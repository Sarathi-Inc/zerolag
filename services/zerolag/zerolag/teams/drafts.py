"""A lead's drafted team members (child projects) and the check of a lead's team."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.change import latest_approved
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import TeamPlan
from zerolag.employees.models import Employee
from zerolag.handoffs.members import Member, _is_task_agent, members_for
from zerolag.teams import (
    MEMBER_NOT_FOUND,
    MEMBER_TEMPLATES,
    NESTED_TEAM,
    NO_SUCH_DRAFT,
    TASK_MEMBER,
)


async def drafts_of(db: AsyncSession, lead_project_id: str) -> dict[str, Project]:
    """The lead's drafted members, by key, in the order they were first drafted."""
    rows = await db.scalars(
        select(Project)
        .where(Project.team_lead_id == lead_project_id, Project.team_key.is_not(None))
        .order_by(Project.created_at, Project.id)
    )
    return {p.team_key: p for p in rows if p.team_key is not None}


async def usable_agents(db: AsyncSession, owner_id: str, lead_project_id: str) -> list[Member]:
    """The owner's agents a team can reuse: hand-off members (chat, io or employee; owned,
    visible), never the lead itself or a member drafted for any team (its own drafts are
    named by key; another lead's members stay that lead's)."""
    drafted = set(
        await db.scalars(
            select(Project.id).where(
                Project.owner_id == owner_id, Project.team_lead_id.is_not(None)
            )
        )
    )
    return [
        m
        for m in await members_for(db, owner_id, None)
        if m.project_id != lead_project_id and m.project_id not in drafted
    ]


async def check_team(
    db: AsyncSession, owner_id: str, lead_project_id: str, team: TeamPlan
) -> str | None:
    """Why the team can't be used as planned (a plain sentence), or None."""
    usable = {m.project_id for m in await usable_agents(db, owner_id, lead_project_id)}
    for member in team.members:
        agent_id = member.agent_id
        if agent_id is None or agent_id in usable:
            continue
        visible = await db.scalar(
            select(Project.id).where(
                Project.id == agent_id,
                Project.owner_id == owner_id,
                Project.owner_visible(),
                Project.id != lead_project_id,
            )
        )
        if visible is not None and await _is_task_agent(db, agent_id):
            return TASK_MEMBER
        return MEMBER_NOT_FOUND
    drafts = await drafts_of(db, lead_project_id)
    for member in team.members:
        if member.draft_key is None:
            continue
        draft = drafts.get(member.draft_key)
        if draft is None:
            return NO_SUCH_DRAFT
        # the draft's own chat may have changed its plan since it was drafted
        latest = await db.scalar(
            select(PrdVersion.data)
            .where(PrdVersion.project_id == draft.id)
            .order_by(PrdVersion.version.desc())
            .limit(1)
        )
        plan = latest if isinstance(latest, dict) else {}
        if plan.get("template") not in MEMBER_TEMPLATES:
            return TASK_MEMBER if plan.get("template") == "task" else NO_SUCH_DRAFT
        if plan.get("team") is not None:
            return NESTED_TEAM
    return None


async def drop_unnamed_drafts(
    db: AsyncSession, lead_project_id: str, team: TeamPlan | None
) -> None:
    """Drafts the lead's new plan no longer names: one never approved is deleted; one already
    approved (built or activated for an earlier version) stays the owner's, as a plain agent.
    The caller commits."""
    named = {m.draft_key for m in team.members} if team is not None else set()
    for key, draft in (await drafts_of(db, lead_project_id)).items():
        if key in named:
            continue
        employee = await db.scalar(select(Employee.id).where(Employee.project_id == draft.id))
        if employee is None and await latest_approved(db, draft.id) is None:
            await db.delete(draft)
        else:
            draft.team_lead_id = None
            draft.team_key = None
    await db.flush()
