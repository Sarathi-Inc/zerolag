"""The one place access is decided: may this person do this to that thing?

Being in the same organisation grants nothing by itself: a colleague reaches a colleague's
thing only through a share (to the whole organisation, to one of its departments, or to them
by name as a co-editor), and only while both are still in that organisation. Membership is
read on every check, never cached. A person always reaches what they own, and an agent's
remaining collaborators (a `ProjectCollaborator` row, from before co-editors; those in the
owner's organisation became co-editors) may use and edit it, never manage it.

Levels are per kind (`LEVELS`): an agent or a skill is shared to use or edit, a memory fact
to use only, and an app connection to read, draft or act (act covers draft, draft covers
read). Only agents and skills have co-editors (person shares, at edit)."""

from typing import Literal

from sqlalchemy import exists, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.connections.models import Connection
from zerolag.connections.risk import is_draft
from zerolag.memory.models import Memory
from zerolag.orgs.models import Department, DepartmentMember, OrgMember, Share
from zerolag.sharing.models import ProjectCollaborator
from zerolag.skills.models import Skill

# `manage` covers delete, sharing and owner-only settings. `read`, `draft` and `act` are what
# a shared app connection allows.
Action = Literal["use", "edit", "manage", "read", "draft", "act"]


Level = Literal["use", "edit", "read", "draft", "act"]
# Each kind's share levels, lowest first; each level covers itself and those below it. Kept
# in step with the `ck_shares_level` check (`orgs.models`). `manage` is never reached
# through a share.
LEVELS: dict[str, tuple[str, ...]] = {
    "agent": ("use", "edit"),
    "skill": ("use", "edit"),
    "memory": ("use",),
    "connection": ("read", "draft", "act"),
}
_RANK: dict[str, dict[str, int]] = {
    kind: {level: n for n, level in enumerate(levels, start=1)} for kind, levels in LEVELS.items()
}
_COVERS: dict[str, dict[str, tuple[str, ...]]] = {
    kind: {level: levels[: n + 1] for n, level in enumerate(levels)}
    for kind, levels in LEVELS.items()
}


def _owner_enabled():
    """The share's owner can still be reached: their account isn't disabled."""
    return exists().where(User.id == Share.owner_id, User.disabled_at.is_(None)).correlate(Share)


def _live(kind: str):
    """The shared thing still exists and may still be shared (a share has no foreign key),
    so a deleted one's share reaches nobody. A memory fact reaches colleagues only while it is
    an active, unexpired fact the owner stated, not sensitive, about them always (not one
    agent or task), with the owner's memory on; a connection only while it is active. Both
    stop when the owner's account is disabled."""
    if kind == "agent":
        return (
            exists().where(Project.id == Share.thing_id, Project.kind == "agent").correlate(Share)
        )
    if kind == "skill":
        return exists().where(Skill.id == Share.thing_id).correlate(Share)
    if kind == "memory":
        fact = exists().where(
            Memory.id == Share.thing_id,
            Memory.owner_id == Share.owner_id,
            Memory.status == "active",
            Memory.basis == "stated",
            Memory.sensitive.is_(False),
            Memory.applies_to == "always",
            or_(Memory.expires_at.is_(None), Memory.expires_at > func.now()),
        )
        memory_on = exists().where(User.id == Share.owner_id, User.memory_enabled.is_(True))
        return fact.correlate(Share) & memory_on.correlate(Share) & _owner_enabled()
    if kind == "connection":
        connection = exists().where(
            Connection.id == Share.thing_id,
            Connection.owner_id == Share.owner_id,
            Connection.status == "active",
        )
        return connection.correlate(Share) & _owner_enabled()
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
    rank = _RANK.get(kind, {})
    levels = await db.scalars(_reaching(user, kind).where(Share.thing_id == thing_id))
    best = max((s.level for s in levels), key=lambda lv: rank.get(lv, 0), default=None)
    return best  # type: ignore[return-value]


async def visible_ids(db: AsyncSession, user: User, kind: str) -> dict[str, Level]:
    """Ids of things of this kind shared with the person (not their own), highest level each."""
    rank = _RANK.get(kind, {})
    out: dict[str, Level] = {}
    for s in await db.scalars(_reaching(user, kind)):
        if rank.get(s.level, 0) > rank.get(out.get(s.thing_id, ""), 0):
            out[s.thing_id] = s.level  # type: ignore[assignment]
    return out


async def share_level(
    db: AsyncSession, user: User, kind: str, owner_id: str, thing_id: str
) -> Literal["owner", "edit", "use", "read", "draft", "act"] | None:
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
    return level is not None and action in _COVERS.get(kind, {}).get(level, ())


async def connection_approver(db: AsyncSession, share: Share) -> str:
    """Who decides actions on a shared connection: the named approver while they are in the
    owner's organisation and their account is enabled (read on every call), else the
    connection's owner."""
    approver_id = share.approver_id
    if approver_id is None or approver_id == share.owner_id:
        return share.owner_id
    approver = await db.get(User, approver_id)
    if approver is None or approver.disabled_at is not None:
        return share.owner_id
    if not await same_organisation(db, share.owner_id, approver_id):
        return share.owner_id
    return approver_id


# Risks a shared connection never runs, at any level and with any approval.
NEVER_ON_SHARED = ("delete", "pay")


def connection_allows(level: str, action: str, risk: str) -> bool:
    """What a connection shared at this level lets a colleague run, by the action's risk (from
    `connections.risk.classify`, never the model): `read`, reads only; `draft`, also the
    listed drafts (`config/app_risk.yaml` `draft:`); `act`, every other write and send too, but
    never a delete or a payment."""
    if level not in LEVELS["connection"]:
        return False
    if risk == "read":
        return True
    if is_draft(action, risk):  # type: ignore[arg-type]
        return level in ("draft", "act")
    return level == "act" and risk not in NEVER_ON_SHARED


async def connection_shares(
    db: AsyncSession, user: User, app_slug: str | None = None
) -> list[tuple[Share, Connection]]:
    """Colleagues' connections shared with the person (live: active, the owner enabled and in
    their organisation), each with a share that reaches them, oldest share first; only one
    app's when `app_slug` is given. Read on every call, never cached."""
    stmt = (
        _reaching(user, "connection")
        .join(Connection, Connection.id == Share.thing_id)
        .add_columns(Connection)
        .order_by(Share.created_at, Share.id)
    )
    if app_slug is not None:
        stmt = stmt.where(Connection.app == app_slug)
    return [(s, c) for s, c in (await db.execute(stmt)).all()]


def best_connection_shares(
    rows: list[tuple[Share, Connection]],
) -> dict[str, tuple[Share, Connection]]:
    """One shared connection per app: the one with the oldest share (deterministic), at the
    highest level any of its shares gives the person (the oldest of those)."""
    rank = _RANK["connection"]
    chosen: dict[str, str] = {}  # app -> connection id
    best: dict[str, tuple[Share, Connection]] = {}
    for s, c in rows:
        chosen.setdefault(c.app, c.id)
        if chosen[c.app] != c.id:
            continue
        have = best.get(c.app)
        if have is None or rank.get(s.level, 0) > rank.get(have[0].level, 0):
            best[c.app] = (s, c)
    return best


async def connection_level(db: AsyncSession, person: User | str, connection_id: str) -> str | None:
    """The highest level at which this colleague's connection is shared with the person now
    (live, reaching them, the owner in their organisation), else None. Read on every call:
    what a card pinned to the connection is checked against again before it runs."""
    user = person if isinstance(person, User) else await db.get(User, person)
    if user is None:
        return None
    rank = _RANK["connection"]
    levels = [s.level for s, c in await connection_shares(db, user) if c.id == connection_id]
    return max(levels, key=lambda lv: rank.get(lv, 0)) if levels else None
