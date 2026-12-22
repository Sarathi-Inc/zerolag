"""A lead's drafted team members (child projects) and the check of a lead's team."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.change import latest_approved
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import TeamPlan
from zerolag.employees.models import Employee
from zerolag.handoffs.members import (
    Member,
    _is_task_agent,
    _member_from,
    _member_of,
    members_for,
)
from zerolag.orgs.access import can
from zerolag.teams import (
    MEMBER_NOT_FOUND,
    MEMBER_TEMPLATES,
    NESTED_TEAM,
    NO_SUCH_DRAFT,
    OWNER_ADDS_MEMBERS,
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


async def usable_agents(
    db: AsyncSession, owner_id: str, lead_project_id: str, reach: set[str] | None = None
) -> list[Member]:
    """The owner's agents a team can reuse: hand-off members (chat, io or employee; owned,
    visible), never the lead itself or a member drafted for any team (its own drafts are
    named by key; another lead's members stay that lead's). With `reach` (a personal token's
    agents), only those; None is every agent."""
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
        if m.project_id != lead_project_id
        and m.project_id not in drafted
        and (reach is None or m.project_id in reach)
    ]


async def check_team(
    db: AsyncSession,
    owner_id: str,
    lead_project_id: str,
    team: TeamPlan,
    reach: set[str] | None = None,
    *,
    editor: User | None = None,
    kept: set[str] | frozenset[str] = frozenset(),
) -> str | None:
    """Why the team can't be used as planned (a plain sentence), or None. With `reach` (a
    personal token's agents), an agent out of it is not found. With `editor` (a co-editor's
    plan or approval), an agent the team didn't have (`kept`) must be one they can edit
    themselves: never another of the owner's agents (asked first, so the answer says nothing
    of whether it exists).

    A co-editor's personal token has both: `reach` is what its person reaches (their own
    agents and those shared with them), so a member the owner named that isn't shared with the
    co-editor is out of reach and the team is refused with MEMBER_NOT_FOUND, though `kept`
    would allow it. That fails safe: the token never keeps or names an owner's agent it can't
    see; the co-editor approves in the Studio, or the owner does."""
    if editor is not None:
        for member in team.members:
            agent_id = member.agent_id
            if agent_id is None or agent_id in kept:
                continue
            if not await can(db, editor, "edit", "agent", owner_id, agent_id):
                return OWNER_ADDS_MEMBERS
    usable = {m.project_id for m in await usable_agents(db, owner_id, lead_project_id, reach)}
    for member in team.members:
        agent_id = member.agent_id
        if agent_id is None or agent_id in usable:
            continue
        if reach is not None and agent_id not in reach:
            return MEMBER_NOT_FOUND  # never says what an agent out of reach is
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


async def _latest_plan(db: AsyncSession, project_id: str) -> dict[str, Any]:
    data = await db.scalar(
        select(PrdVersion.data)
        .where(PrdVersion.project_id == project_id)
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )
    return data if isinstance(data, dict) else {}


async def team_view(
    db: AsyncSession, owner_id: str, lead_project_id: str, team: Any
) -> list[dict[str, Any]] | None:
    """The lead's team as the plan view shows it: per member its role and why, whether it is
    new, its agent (id, name, template), whether it was found and is ready to be asked, and a
    new member's full latest plan. None when the plan has no team."""
    if not isinstance(team, dict):
        return None
    drafts = await drafts_of(db, lead_project_id)
    rows: list[dict[str, Any]] = []
    for m in team.get("members") or []:
        if not isinstance(m, dict):
            continue
        key, agent_id = m.get("draftKey"), m.get("agentId")
        row: dict[str, Any] = {
            "role": m.get("role"),
            "why": m.get("why"),
            "new": key is not None,
            "agentId": None,
            "name": None,
            "template": None,
            "found": False,
            "ready": False,
            "plan": None,
        }
        if key is not None:
            draft = drafts.get(key)
            if draft is not None:
                plan = await _latest_plan(db, draft.id)
                member = await _member_from(db, draft)
                row.update(
                    agentId=draft.id,
                    name=member.name if member else str(plan.get("name") or draft.title),
                    template=plan.get("template"),
                    found=True,
                    ready=member.ready if member else False,
                    plan=plan or None,
                )
        elif isinstance(agent_id, str):
            row["agentId"] = agent_id
            member = await _member_of(db, owner_id, agent_id)
            if member is not None:
                plan = await _latest_plan(db, agent_id)
                row.update(
                    name=member.name,
                    template=plan.get("template")
                    or ("employee" if member.kind == "employee" else None),
                    found=True,
                    ready=member.ready,
                )
        rows.append(row)
    return rows


async def team_lead_view(db: AsyncSession, project: Project) -> dict[str, str] | None:
    """A drafted member's lead ({id, name}), for its page to point at; None otherwise."""
    if project.team_lead_id is None:
        return None
    lead = await db.scalar(
        select(Project).where(
            Project.id == project.team_lead_id, Project.owner_id == project.owner_id
        )
    )
    if lead is None:
        return None
    member = await _member_from(db, lead)
    plan = await _latest_plan(db, lead.id)
    name = member.name if member else str(plan.get("name") or lead.title)
    return {"id": lead.id, "name": name}
