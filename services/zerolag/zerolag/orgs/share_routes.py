"""Sharing an AI employee with your organisation or one of its departments (Level 10, 2a),
or a built chat or io agent (2c: people try it on its Try page, each in their own test session;
task agents not yet).

GET and PUT `/api/agents/{project_id}/shares` are the owner's: who it can reach, the one
audience it is shared with now (for use), and the knowledge people it reaches will search
through it (`knowledge`, names; `knowledgeLevels`, each with its level and department, so the
Studio can say when that knowledge is narrower than the share). DELETE `/api/shares/{id}` withdraws one share (its owner, or an admin of the
organisation it was made to). Anyone else gets "not found". Who a share reaches is decided in
`orgs.access`; writes are committed before the response is sent.

`/api/agents/{project_id}/coeditors`: the owner lists, adds (a colleague by email) and removes
co-editors (edit shares to one person); an org admin may remove one in their organisation,
and a co-editor may leave (`DELETE …/coeditors/me`). The owner's remaining collaborators from
outside their organisation are listed apart, removed through the collaborator route.

`/api/skills/{name}/shares` and `/api/skills/{name}/coeditors` do the same for a skill in the
owner's library (Level 10, 2c): one audience at a time for `use` or `edit`, and co-editors
(edit shares to one colleague, ten at most), who may leave (`DELETE …/coeditors/me`). Zerolag's skills belong to nobody: not found."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.accounts.service import normalize_email
from zerolag.assistant.routes import session_only
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.http import require_json
from zerolag.knowledge.models import AgentConnection, DocumentSwitch, KbGroup
from zerolag.orgs import service, shares
from zerolag.orgs.access import can, readable_kb_ids, same_organisation
from zerolag.orgs.models import Department, Organisation, OrgMember, Share
from zerolag.orgs.service import NOT_FOUND, OrgError
from zerolag.runtime import agents, preview
from zerolag.sharing.models import ProjectCollaborator
from zerolag.skills.models import Skill
from zerolag_knowledge.models import Document, KnowledgeBase

router = APIRouter(tags=["sharing"], dependencies=[Depends(session_only)])
Json = Depends(require_json)
Person = Annotated[User, Depends(current_user)]

# The audiences this route chooses between; co-editors (person shares) are kept apart.
AUDIENCES = ("organisation", "department")
USE_ONLY = "For now you can share an AI employee for use only."
TASK_AGENTS = "Task agents can't be shared for use yet."
NOT_BUILT = "Build the agent before you share it."
SKILL_LEVELS = "A skill can be shared for use or for edit."


class DepartmentAudience(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department_id: str


class AudienceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audience: Literal["only_me", "organisation"] | DepartmentAudience
    level: str = "use"


def _refuse(e: OrgError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.detail)


async def _owned(db: AsyncSession, user: User, project_id: str) -> Project:
    """The agent, when the person may manage it (its owner). Anyone else: not found."""
    p = await db.get(Project, project_id)
    if (
        p is None
        or p.kind != "agent"
        or not await can(db, user, "manage", "agent", p.owner_id, p.id)
    ):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return p


async def _names(db: AsyncSession, rows: list[Share]) -> dict[str, str]:
    """Each audience's name: the organisation's or the department's."""
    org_ids = [s.audience_id for s in rows if s.audience_kind == "organisation"]
    dep_ids = [s.audience_id for s in rows if s.audience_kind == "department"]
    out: dict[str, str] = {}
    if org_ids:
        found = await db.execute(
            select(Organisation.id, Organisation.name).where(Organisation.id.in_(org_ids))
        )
        out |= {i: n for i, n in found.all()}
    if dep_ids:
        found = await db.execute(
            select(Department.id, Department.name).where(Department.id.in_(dep_ids))
        )
        out |= {i: n for i, n in found.all()}
    return out


async def _knowledge(db: AsyncSession, project: Project) -> list[dict]:
    """The collections this agent searches (connected, switched on, and readable by its owner
    now): people it is shared with can search them through it. Each with its level
    (`personal`, `company` or `department`) and its department's id, by name."""
    rows = (
        await db.execute(
            select(KnowledgeBase.name, KbGroup.kb_id, KbGroup.department_id)
            .join(AgentConnection, AgentConnection.kb_id == KnowledgeBase.id)
            .outerjoin(KbGroup, KbGroup.kb_id == KnowledgeBase.id)
            .where(
                AgentConnection.agent_id == project.id,
                AgentConnection.enabled.is_(True),
                KnowledgeBase.id.in_(readable_kb_ids(project.owner_id)),
            )
            .order_by(KnowledgeBase.name, KnowledgeBase.id)
        )
    ).all()
    return [
        {
            "name": name,
            "group": "personal" if grouped is None else "department" if dep else "company",
            "department_id": dep,
        }
        for name, grouped, dep in rows
    ]


async def _own_documents(db: AsyncSession, project: Project) -> bool:
    """Whether the agent's own knowledge base holds a document it searches (current, not
    failed, not switched off): people it is shared with can search those through it too."""
    found = await db.scalar(
        select(Document.id)
        .join(KnowledgeBase, KnowledgeBase.id == Document.kb_id)
        .outerjoin(
            DocumentSwitch,
            (DocumentSwitch.document_id == Document.id) & (DocumentSwitch.agent_id == project.id),
        )
        .where(
            KnowledgeBase.account_id == project.owner_id,
            KnowledgeBase.level == "agent",
            KnowledgeBase.agent_id == project.id,
            Document.superseded_by.is_(None),
            Document.status != "failed",
            DocumentSwitch.enabled.is_not(False),
        )
        .limit(1)
    )
    return found is not None


async def audience_view(db: AsyncSession, user: User, kind: str, thing_id: str) -> dict:
    """Who the person can share this thing with (their organisation, then its departments)
    and the group shares it has now. Also the shape of a collection's share dialog."""
    m = await service.membership(db, user.id)
    org = await db.get(Organisation, m.org_id)
    departments = await db.scalars(
        select(Department)
        .where(Department.org_id == m.org_id, Department.is_default.is_(False))
        .order_by(Department.name, Department.id)
    )
    rows = await shares.shares_of(db, kind, thing_id, AUDIENCES)
    names = await _names(db, rows)
    return {
        # Everyone is the organisation itself: it is not listed again as a department.
        "audiences": [{"kind": "organisation", "id": org.id, "name": org.name}]
        + [{"kind": "department", "id": d.id, "name": d.name} for d in departments],
        "shares": [
            {
                "id": s.id,
                "audience_kind": s.audience_kind,
                "audience_id": s.audience_id,
                "name": names.get(s.audience_id, ""),
                "level": s.level,
            }
            for s in rows
        ],
    }


async def set_audience(
    db: AsyncSession, user: User, kind: str, thing_id: str, body: AudienceIn
) -> None:
    """Share it with the one audience the body names, for use, replacing any earlier one;
    `only_me` withdraws them all. Person shares (co-editors) are left as they are. The
    caller holds the thing's row lock."""
    keep: str | None = None
    if body.audience == "organisation":
        org_id = (await service.membership(db, user.id)).org_id
        keep = (await shares.share(db, user, kind, thing_id, "organisation", org_id)).id
    elif isinstance(body.audience, DepartmentAudience):
        keep = (
            await shares.share(db, user, kind, thing_id, "department", body.audience.department_id)
        ).id
    for s in await shares.shares_of(db, kind, thing_id, AUDIENCES):
        if s.id != keep:
            await shares.withdraw(db, user, s.id)


async def _view(db: AsyncSession, user: User, project: Project) -> dict:
    knowledge = await _knowledge(db, project)
    return {
        **await audience_view(db, user, "agent", project.id),
        "knowledge": [k["name"] for k in knowledge],
        "knowledgeLevels": knowledge,
        "ownDocuments": await _own_documents(db, project),
    }


@router.get("/api/agents/{project_id}/shares")
async def get_shares(project_id: str, db: Db, user: Person) -> dict:
    project = await _owned(db, user, project_id)
    try:
        out = await _view(db, user, project)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return out


async def _not_shareable(db: AsyncSession, project: Project) -> str | None:
    """Why the agent can't be shared for use (None: it can): an AI employee always can; a chat
    or io agent once it has a built version (people try it on its Try page, 2c); a task agent
    not yet."""
    if await db.scalar(select(Employee.id).where(Employee.project_id == project.id)) is not None:
        return None
    build = await agents.current_build(db, project.id)
    template = (await agents.plan_of(db, build)).get("template") if build is not None else None
    if template == "task":
        return TASK_AGENTS
    if project.status != "ready" or template not in preview.USE_TEMPLATES:
        return NOT_BUILT
    return None


@router.put("/api/agents/{project_id}/shares", dependencies=[Json])
async def set_shares(project_id: str, body: AudienceIn, db: Db, user: Person) -> dict:
    """Share it with one audience for use, replacing any earlier one; `only_me` withdraws
    them all. Builder's call for 2a: one audience at a time. Co-editors are left as they
    are."""
    project = await _owned(db, user, project_id)
    if body.level != "use":
        raise HTTPException(status_code=400, detail=USE_ONLY)
    if body.audience != "only_me" and (refused := await _not_shareable(db, project)):
        raise HTTPException(status_code=409, detail=refused)
    # One writer at a time per agent, so two changes leave one audience.
    await db.refresh(project, with_for_update=True)
    try:
        await set_audience(db, user, "agent", project.id, body)
        out = await _view(db, user, project)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return out


@router.delete("/api/shares/{share_id}", status_code=204, dependencies=[Json])
async def delete_share(share_id: str, db: Db, user: Person) -> Response:
    try:
        await shares.withdraw(db, user, share_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


# --- co-editors ---------------------------------------------------------------------------------


class CoeditorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=320)


async def _coeditors(db: AsyncSession, project: Project) -> dict:
    """The agent's co-editors, oldest first (`live`: still in the owner's organisation; one
    who left reaches nothing, and is listed so the owner can remove them), and its remaining
    collaborators from outside the organisation."""
    rows = (
        await db.execute(
            select(Share, User.email)
            .outerjoin(User, User.id == Share.audience_id)
            .where(
                Share.kind == "agent",
                Share.thing_id == project.id,
                Share.audience_kind == "person",
            )
            .order_by(Share.created_at, Share.id)
        )
    ).all()
    outside = (
        await db.execute(
            select(ProjectCollaborator.user_id, User.email)
            .join(User, User.id == ProjectCollaborator.user_id)
            .where(ProjectCollaborator.project_id == project.id)
            .order_by(ProjectCollaborator.created_at, ProjectCollaborator.user_id)
        )
    ).all()
    return {
        "coeditors": [
            {
                "share_id": s.id,
                "user_id": s.audience_id,
                "email": email,
                "live": await same_organisation(db, project.owner_id, s.audience_id),
            }
            for s, email in rows
        ],
        "outside": [{"user_id": uid, "email": email} for uid, email in outside],
    }


@router.get("/api/agents/{project_id}/coeditors")
async def get_coeditors(project_id: str, db: Db, user: Person) -> dict:
    project = await _owned(db, user, project_id)
    out = await _coeditors(db, project)
    await db.commit()
    return out


@router.post("/api/agents/{project_id}/coeditors", status_code=201, dependencies=[Json])
async def add_coeditor(project_id: str, body: CoeditorIn, db: Db, user: Person) -> dict:
    """Make a colleague (by their email) a co-editor. Anyone who isn't a member of the
    owner's organisation now, or no account at all, gets the same 422."""
    project = await _owned(db, user, project_id)
    email = normalize_email(body.email)
    person = await db.scalar(
        select(User)
        .join(OrgMember, OrgMember.user_id == User.id)
        .where(User.email == email, User.disabled_at.is_(None))
    )
    if person is None:
        raise HTTPException(status_code=422, detail=shares.NOT_IN_ORG)
    try:
        await shares.share(db, user, "agent", project.id, "person", person.id, "edit")
    except OrgError as e:
        raise _refuse(e) from None
    out = await _coeditors(db, project)
    await db.commit()
    return out


# Declared before `/coeditors/{share_id}`, so "me" is never read as a share id.
@router.delete("/api/agents/{project_id}/coeditors/me", status_code=204, dependencies=[Json])
async def leave_agent(project_id: str, db: Db, user: Person) -> Response:
    """A co-editor stops being one (Leave)."""
    try:
        await shares.leave(db, user, project_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


@router.delete(
    "/api/agents/{project_id}/coeditors/{share_id}", status_code=204, dependencies=[Json]
)
async def remove_coeditor(project_id: str, share_id: str, db: Db, user: Person) -> Response:
    """The owner, or an admin of the organisation the co-editor is in, removes one."""
    s = await db.get(Share, share_id)
    if s is None or s.kind != "agent" or s.thing_id != project_id or s.audience_kind != "person":
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    try:
        await shares.withdraw(db, user, share_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


# --- skills ---------------------------------------------------------------------------------


async def _owned_skill(db: AsyncSession, user: User, name: str) -> Skill:
    """The person's own skill of that name, when they may manage it. Anyone else's (shared
    with them or not) and Zerolag's: not found."""
    skill = await db.scalar(select(Skill).where(Skill.owner_id == user.id, Skill.name == name))
    if skill is None or not await can(db, user, "manage", "skill", user.id, skill.id):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return skill


async def _skill_coeditors(db: AsyncSession, skill: Skill) -> list[dict]:
    rows = (
        await db.execute(
            select(Share, User.email)
            .outerjoin(User, User.id == Share.audience_id)
            .where(
                Share.kind == "skill",
                Share.thing_id == skill.id,
                Share.audience_kind == "person",
            )
            .order_by(Share.created_at, Share.id)
        )
    ).all()
    assert skill.owner_id is not None
    return [
        {
            "share_id": s.id,
            "user_id": s.audience_id,
            "email": email,
            "live": await same_organisation(db, skill.owner_id, s.audience_id),
        }
        for s, email in rows
    ]


async def _skill_view(db: AsyncSession, user: User, skill: Skill) -> dict:
    m = await service.membership(db, user.id)
    org = await db.get(Organisation, m.org_id)
    departments = await db.scalars(
        select(Department)
        .where(Department.org_id == m.org_id, Department.is_default.is_(False))
        .order_by(Department.name, Department.id)
    )
    rows = await shares.shares_of(db, "skill", skill.id, AUDIENCES)
    names = await _names(db, rows)
    return {
        "audiences": [{"kind": "organisation", "id": org.id, "name": org.name}]
        + [{"kind": "department", "id": d.id, "name": d.name} for d in departments],
        "shares": [
            {
                "id": s.id,
                "audience_kind": s.audience_kind,
                "audience_id": s.audience_id,
                "name": names.get(s.audience_id, ""),
                "level": s.level,
            }
            for s in rows
        ],
        "coeditors": await _skill_coeditors(db, skill),
    }


@router.get("/api/skills/{name}/shares")
async def get_skill_shares(name: str, db: Db, user: Person) -> dict:
    skill = await _owned_skill(db, user, name)
    try:
        out = await _skill_view(db, user, skill)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return out


@router.put("/api/skills/{name}/shares", dependencies=[Json])
async def set_skill_shares(name: str, body: AudienceIn, db: Db, user: Person) -> dict:
    """Share the skill with one audience (use or edit), replacing any earlier one; `only_me`
    withdraws them all. Co-editors are left as they are. Agents pinning it lose it from
    their next run once no share reaches their owner."""
    skill = await _owned_skill(db, user, name)
    if body.level not in ("use", "edit"):
        raise HTTPException(status_code=400, detail=SKILL_LEVELS)
    # One writer at a time per skill, so two changes leave one audience.
    await db.refresh(skill, with_for_update=True)
    try:
        keep: str | None = None
        if body.audience == "organisation":
            org_id = (await service.membership(db, user.id)).org_id
            row = await shares.share(
                db, user, "skill", skill.id, "organisation", org_id, body.level
            )
            keep = row.id
        elif isinstance(body.audience, DepartmentAudience):
            row = await shares.share(
                db, user, "skill", skill.id, "department", body.audience.department_id, body.level
            )
            keep = row.id
        for s in await shares.shares_of(db, "skill", skill.id, AUDIENCES):
            if s.id != keep:
                await shares.withdraw(db, user, s.id)
        out = await _skill_view(db, user, skill)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return out


@router.post("/api/skills/{name}/coeditors", status_code=201, dependencies=[Json])
async def add_skill_coeditor(name: str, body: CoeditorIn, db: Db, user: Person) -> dict:
    """Let one colleague (by their email) change the skill. Anyone who isn't a member of the
    owner's organisation now, or no account at all, gets the same 422."""
    skill = await _owned_skill(db, user, name)
    email = normalize_email(body.email)
    person = await db.scalar(
        select(User)
        .join(OrgMember, OrgMember.user_id == User.id)
        .where(User.email == email, User.disabled_at.is_(None))
    )
    if person is None:
        raise HTTPException(status_code=422, detail=shares.NOT_IN_ORG)
    try:
        await shares.share(db, user, "skill", skill.id, "person", person.id, "edit")
        out = await _skill_view(db, user, skill)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return out


# Declared before `/coeditors/{share_id}`, so "me" is never read as a share id.
@router.delete("/api/skills/{name}/coeditors/me", status_code=204, dependencies=[Json])
async def leave_skill(
    name: str,
    db: Db,
    user: Person,
    owner: Annotated[str | None, Query(max_length=64)] = None,
) -> Response:
    """A co-editor stops being one (Leave): of the skill of that name they co-edit (`owner`
    picks one when two colleagues' skills share the name)."""
    stmt = (
        select(Skill.id)
        .join(Share, Share.thing_id == Skill.id)
        .where(
            Skill.name == name,
            Share.kind == "skill",
            Share.audience_kind == "person",
            Share.audience_id == user.id,
        )
        .order_by(Share.created_at, Share.id)
    )
    if owner is not None:
        stmt = stmt.where(Skill.owner_id == owner)
    skill_id = await db.scalar(stmt.limit(1))
    if skill_id is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    try:
        await shares.leave(db, user, skill_id, "skill")
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


@router.delete("/api/skills/{name}/coeditors/{share_id}", status_code=204, dependencies=[Json])
async def remove_skill_coeditor(name: str, share_id: str, db: Db, user: Person) -> Response:
    """The owner, or an admin of the organisation the co-editor is in, removes one."""
    s = await db.get(Share, share_id)
    skill = await db.get(Skill, s.thing_id) if s is not None and s.kind == "skill" else None
    if skill is None or skill.name != name or s.audience_kind != "person":
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    try:
        await shares.withdraw(db, user, share_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)
