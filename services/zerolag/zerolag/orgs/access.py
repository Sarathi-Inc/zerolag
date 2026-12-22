"""The one place access is decided: may this person do this to that thing?

Being in the same organisation grants nothing by itself: a colleague reaches a colleague's
thing only through a share (to the whole organisation, to one of its departments, or to them
by name as a co-editor), and only while both are still in that organisation. Membership is
read on every check, never cached. A person always reaches what they own, and an agent's
remaining collaborators (a `ProjectCollaborator` row, from before co-editors; those in the
owner's organisation became co-editors) may use and edit it, never manage it."""

from typing import Literal

from sqlalchemy import exists, false, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.orgs.models import Department, DepartmentMember, OrgMember, Share
from zerolag.sharing.models import ProjectCollaborator
from zerolag.skills.models import Skill

# `manage` covers delete, sharing and owner-only settings.
Action = Literal["use", "edit", "manage"]


Level = Literal["use", "edit"]
_RANK = {"use": 1, "edit": 2}
# What each share level covers. `manage` is never reached through a share.
_COVERS: dict[str, tuple[str, ...]] = {"use": ("use",), "edit": ("use", "edit")}


def _live(kind: str):
    """The shared thing still exists (a share has no foreign key: it names an agent or a
    skill), so a deleted one's share reaches nobody."""
    if kind == "agent":
        return (
            exists().where(Project.id == Share.thing_id, Project.kind == "agent").correlate(Share)
        )
    if kind == "skill":
        return exists().where(Skill.id == Share.thing_id).correlate(Share)
    return false()


def _reaching(user: User, kind: str):
    """Shares of this kind that reach the person: made to their organisation, to a
    department they are in, or to them by name (a co-editor), by an owner who is still in
    that same organisation."""
    owner_org = (
        select(OrgMember.org_id)
        .where(OrgMember.user_id == Share.owner_id)
        .correlate(Share)
        .scalar_subquery()
    )
    mine = select(OrgMember.org_id).where(OrgMember.user_id == user.id).scalar_subquery()
    in_department = (
        exists()
        .where(
            DepartmentMember.department_id == Share.audience_id,
            DepartmentMember.user_id == user.id,
            Department.id == DepartmentMember.department_id,
            Department.org_id == owner_org,
            # Defence in depth: the department is in the person's own organisation too.
            Department.org_id == mine,
        )
        .correlate(Share)
    )
    return select(Share).where(
        Share.kind == kind,
        Share.owner_id != user.id,
        _live(kind),
        or_(
            (Share.audience_kind == "organisation")
            & (Share.audience_id == mine)
            & (Share.audience_id == owner_org),
            (Share.audience_kind == "department") & in_department,
            (Share.audience_kind == "person")
            & (Share.audience_id == user.id)
            & (owner_org == mine),
        ),
    )


async def _shared_level(db: AsyncSession, user: User, kind: str, thing_id: str) -> Level | None:
    levels = await db.scalars(_reaching(user, kind).where(Share.thing_id == thing_id))
    best = max((s.level for s in levels), key=_RANK.__getitem__, default=None)
    return best  # type: ignore[return-value]


async def visible_ids(db: AsyncSession, user: User, kind: str) -> dict[str, Level]:
    """Ids of things of this kind shared with the person (not their own), highest level each."""
    out: dict[str, Level] = {}
    for s in await db.scalars(_reaching(user, kind)):
        if _RANK[s.level] > _RANK.get(out.get(s.thing_id, ""), 0):
            out[s.thing_id] = s.level  # type: ignore[assignment]
    return out


async def share_level(
    db: AsyncSession, user: User, kind: str, owner_id: str, thing_id: str
) -> Literal["owner", "edit", "use"] | None:
    if owner_id == user.id:
        return "owner"
    return await _shared_level(db, user, kind, thing_id)


async def same_organisation(db: AsyncSession, user_id: str, other_id: str) -> bool:
    """Both people are in one organisation now (read on every call, never cached)."""
    orgs = (
        await db.scalars(select(OrgMember.org_id).where(OrgMember.user_id.in_((user_id, other_id))))
    ).all()
    return len(orgs) == 2 and orgs[0] == orgs[1]


async def is_collaborator(db: AsyncSession, user: User, project_id: str) -> bool:
    """A collaborator of this agent (a `ProjectCollaborator` row): they edit it acting as its
    owner. Someone it is only shared with (a share) is not one."""
    row = await db.scalar(
        select(ProjectCollaborator.user_id).where(
            ProjectCollaborator.project_id == project_id,
            ProjectCollaborator.user_id == user.id,
        )
    )
    return row is not None


async def can(
    db: AsyncSession, user: User, action: Action, kind: str, owner_id: str, thing_id: str
) -> bool:
    if owner_id == user.id:
        return True
    if kind == "agent" and action in ("use", "edit") and await is_collaborator(db, user, thing_id):
        return True
    level = await _shared_level(db, user, kind, thing_id)
    return level is not None and action in _COVERS[level]
