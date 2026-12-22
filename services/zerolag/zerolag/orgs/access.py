"""The one place access is decided: may this person do this to that thing?

Being in the same organisation grants nothing by itself: a colleague reaches a colleague's
thing only through a share (to the whole organisation, to one of its departments, or to them
by name as a co-editor), and only while both are still in that organisation. Membership is
read on every check, never cached. A person always reaches what they own, and an agent's
remaining collaborators (a `ProjectCollaborator` row, from before co-editors; those in the
owner's organisation became co-editors) may use and edit it, never manage it."""

from typing import Literal

from sqlalchemy import Select, exists, false, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.knowledge.models import KbEditor, KbGroup
from zerolag.orgs.models import Department, DepartmentMember, OrgMember, Share
from zerolag.sharing.models import ProjectCollaborator
from zerolag.skills.models import Skill
from zerolag_knowledge.models import KnowledgeBase

# `manage` covers delete, sharing and owner-only settings.
Action = Literal["use", "edit", "manage"]


Level = Literal["use", "edit"]
_RANK = {"use": 1, "edit": 2}
# What each share level covers. `manage` is never reached through a share.
_COVERS: dict[str, tuple[str, ...]] = {"use": ("use",), "edit": ("use", "edit")}


def _live(kind: str):
    """The shared thing still exists (a share has no foreign key: it names an agent, a skill
    or a personal collection), so a deleted one's share reaches nobody. A collection that has
    become a group one is no longer a personal one, so its old shares reach nobody either."""
    if kind == "agent":
        return (
            exists().where(Project.id == Share.thing_id, Project.kind == "agent").correlate(Share)
        )
    if kind == "skill":
        return exists().where(Skill.id == Share.thing_id).correlate(Share)
    if kind == "wiki":
        return (
            exists()
            .where(
                KnowledgeBase.id == Share.thing_id,
                KnowledgeBase.level == "company",
                # Defence in depth: only the collection's owner shares it.
                KnowledgeBase.account_id == Share.owner_id,
                ~exists().where(KbGroup.kb_id == KnowledgeBase.id),
            )
            .correlate(Share)
        )
    return false()


def _reaching(user: User, kind: str):
    return _reaching_id(user.id, kind)


def _reaching_id(user_id: str, kind: str):
    """Shares of this kind that reach the person: made to their organisation, to a
    department they are in, or to them by name (a co-editor), by an owner who is still in
    that same organisation. A collection (`wiki`) is never shared with a person by name: its
    named editors are `KbEditor` rows."""
    owner_org = (
        select(OrgMember.org_id)
        .where(OrgMember.user_id == Share.owner_id)
        .correlate(Share)
        .scalar_subquery()
    )
    mine = select(OrgMember.org_id).where(OrgMember.user_id == user_id).scalar_subquery()
    in_department = (
        exists()
        .where(
            DepartmentMember.department_id == Share.audience_id,
            DepartmentMember.user_id == user_id,
            Department.id == DepartmentMember.department_id,
            Department.org_id == owner_org,
            # Defence in depth: the department is in the person's own organisation too.
            Department.org_id == mine,
        )
        .correlate(Share)
    )
    audiences = [
        (Share.audience_kind == "organisation")
        & (Share.audience_id == mine)
        & (Share.audience_id == owner_org),
        (Share.audience_kind == "department") & in_department,
    ]
    if kind != "wiki":
        audiences.append(
            (Share.audience_kind == "person") & (Share.audience_id == user_id) & (owner_org == mine)
        )
    return select(Share).where(
        Share.kind == kind,
        Share.owner_id != user_id,
        _live(kind),
        or_(*audiences),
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


# Collections ("wiki" in code). A personal collection is a company-level knowledge base with no
# `KbGroup` row; a group collection is the company's (no department) or a department's.
WikiLevel = Literal["manage", "edit", "use"]


async def _wiki_access(
    db: AsyncSession, user: User, kb: KnowledgeBase
) -> tuple[WikiLevel | None, bool]:
    """The person's level on this collection and whether they may read its documents."""
    if kb.level != "company":
        return None, False
    group = await db.get(KbGroup, kb.id)
    is_editor = (
        await db.scalar(
            select(KbEditor.user_id).where(KbEditor.kb_id == kb.id, KbEditor.user_id == user.id)
        )
        is not None
    )
    if group is None:
        if kb.account_id == user.id:
            return "manage", True
        if is_editor and await same_organisation(db, user.id, kb.account_id):
            return "edit", True
        if await _shared_level(db, user, "wiki", kb.id) is not None:
            return "use", True  # a collection is only ever shared for use
        return None, False
    member = await db.scalar(select(OrgMember).where(OrgMember.user_id == user.id))
    if member is None or member.org_id != group.org_id:
        return None, False
    in_group = group.department_id is None or (
        await db.scalar(
            select(DepartmentMember.user_id).where(
                DepartmentMember.department_id == group.department_id,
                DepartmentMember.user_id == user.id,
                Department.id == DepartmentMember.department_id,
                Department.org_id == group.org_id,
            )
        )
        is not None
    )
    if in_group and is_editor:
        return "manage", True
    if member.role == "admin":
        # An admin names editors and can delete, but reads only a group they are in.
        return "manage", in_group
    if in_group:
        return "use", True
    return None, False


async def wiki_access(
    db: AsyncSession, user: User, kb: KnowledgeBase
) -> tuple[WikiLevel | None, bool]:
    """`wiki_level` and `can_read_wiki` at once (one pass of queries), for routes."""
    return await _wiki_access(db, user, kb)


async def wiki_level(db: AsyncSession, user: User, kb: KnowledgeBase) -> WikiLevel | None:
    """`manage`, `edit`, `use` or None (no access: routes answer it as not found)."""
    return (await _wiki_access(db, user, kb))[0]


async def can_read_wiki(db: AsyncSession, user: User, kb: KnowledgeBase) -> bool:
    """May list and search its documents: any level, except an admin outside the group."""
    return (await _wiki_access(db, user, kb))[1]


def readable_kb_ids(user_id: str) -> Select:
    """Every collection the person may read, as a select of `KnowledgeBase.id` (scopes embed
    it). Agrees with `can_read_wiki`: own personal ones, personal ones they are a named
    editor of (while in the owner's organisation), personal ones shared with them, and group
    ones of their organisation or of a department they are in."""
    personal = ~exists().where(KbGroup.kb_id == KnowledgeBase.id)
    own = select(KnowledgeBase.id).where(
        KnowledgeBase.level == "company", KnowledgeBase.account_id == user_id, personal
    )
    owner_m, me_m = aliased(OrgMember), aliased(OrgMember)
    edited = (
        select(KnowledgeBase.id)
        .join(KbEditor, KbEditor.kb_id == KnowledgeBase.id)
        .join(owner_m, owner_m.user_id == KnowledgeBase.account_id)
        .join(me_m, (me_m.user_id == KbEditor.user_id) & (me_m.org_id == owner_m.org_id))
        .where(KbEditor.user_id == user_id, KnowledgeBase.level == "company", personal)
    )
    shared = _reaching_id(user_id, "wiki").with_only_columns(Share.thing_id)
    mine = select(OrgMember.org_id).where(OrgMember.user_id == user_id).scalar_subquery()
    in_department = exists().where(
        DepartmentMember.department_id == KbGroup.department_id,
        DepartmentMember.user_id == user_id,
        Department.id == DepartmentMember.department_id,
        Department.org_id == KbGroup.org_id,
    )
    grouped = (
        select(KnowledgeBase.id)
        .join(KbGroup, KbGroup.kb_id == KnowledgeBase.id)
        .where(
            KnowledgeBase.level == "company",
            KbGroup.org_id == mine,
            or_(KbGroup.department_id.is_(None), in_department),
        )
    )
    u = union(own, edited, shared, grouped).subquery()
    return select(u.c[0])


async def group_label(
    db: AsyncSession, kb_id: str
) -> tuple[Literal["personal", "company", "department"], str | None]:
    """Which level a collection is at, and its department's name for a department one."""
    group = await db.get(KbGroup, kb_id)
    if group is None:
        return "personal", None
    if group.department_id is None:
        return "company", None
    return "department", await db.scalar(
        select(Department.name).where(Department.id == group.department_id)
    )
