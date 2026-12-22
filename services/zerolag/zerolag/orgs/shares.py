"""Sharing a thing you own (an agent, a skill, a personal collection, a memory fact or an app
connection) with your organisation, one of its departments, or one colleague by name (a
co-editor: an agent or a skill shared at edit level with a `person` audience). A personal
collection (kind `wiki`) is shared for use with the organisation or a department only. Who a
share reaches is decided in `orgs.access`; this module only creates, lists and withdraws them."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.connections.models import Connection
from zerolag.knowledge.models import KbGroup
from zerolag.memory.models import Memory
from zerolag.orgs import service
from zerolag.orgs.access import LEVELS, same_organisation
from zerolag.orgs.models import Department, DepartmentMember, OrgMember, Share
from zerolag.orgs.service import NOT_FOUND, OrgError
from zerolag.skills.models import Skill
from zerolag_knowledge.models import KnowledgeBase

MAX_COEDITORS = 10
NOT_IN_ORG = "Only people in your organisation can be co-editors."
TOO_MANY_COEDITORS = "An agent can have up to 10 co-editors."
TOO_MANY_SKILL_COEDITORS = "A skill can have up to 10 co-editors."
APPROVER_NOT_IN_ORG = "The approver must be in your organisation."


async def _owns(db: AsyncSession, by: User, kind: str, thing_id: str) -> bool:
    if kind == "agent":
        p = await db.get(Project, thing_id)
        return p is not None and p.kind == "agent" and p.owner_id == by.id
    if kind == "skill":
        s = await db.get(Skill, thing_id)
        return s is not None and s.owner_id == by.id
    if kind == "memory":
        m = await db.get(Memory, thing_id)
        return m is not None and m.owner_id == by.id
    if kind == "connection":
        c = await db.get(Connection, thing_id)
        return c is not None and c.owner_id == by.id
    if kind == "wiki":  # a personal collection: a group one is read by its group already
        kb = await db.get(KnowledgeBase, thing_id)
        return (
            kb is not None
            and kb.level == "company"
            and kb.account_id == by.id
            and await db.get(KbGroup, thing_id) is None
        )
    return False


async def share(
    db: AsyncSession,
    by: User,
    kind: str,
    thing_id: str,
    audience_kind: str,
    audience_id: str,
    level: str = "use",
    approver_id: str | None = None,
) -> Share:
    """Share at one of the kind's levels (`orgs.access.LEVELS`). A connection share may name
    who approves its actions: someone in the owner's organisation (naming the owner, or no
    one, means the owner). Sharing again sets the level and the approver anew."""
    if level not in LEVELS.get(kind, ()) or not await _owns(db, by, kind, thing_id):
        raise OrgError(404, NOT_FOUND)
    if approver_id is not None and kind != "connection":
        raise OrgError(404, NOT_FOUND)
    if approver_id == by.id:
        approver_id = None
    if kind == "wiki" and (level != "use" or audience_kind == "person"):
        raise OrgError(404, NOT_FOUND)
    m = await service.membership(db, by.id)
    if audience_kind == "person":
        return await _share_with_person(db, by, kind, thing_id, audience_id, level)
    if approver_id is not None and not await same_organisation(db, by.id, approver_id):
        raise OrgError(422, APPROVER_NOT_IN_ORG)
    if audience_kind == "organisation":
        ok = audience_id == m.org_id
    elif audience_kind == "department":
        d = await db.get(Department, audience_id)
        ok = d is not None and d.org_id == m.org_id
        if ok and d.is_default:  # Everyone is stored as the organisation
            audience_kind, audience_id = "organisation", m.org_id
    else:
        ok = False
    if not ok:
        raise OrgError(404, NOT_FOUND)
    row = await db.scalar(
        select(Share).where(
            Share.kind == kind,
            Share.thing_id == thing_id,
            Share.audience_kind == audience_kind,
            Share.audience_id == audience_id,
        )
    )
    if row is None:
        row = Share(
            kind=kind,
            thing_id=thing_id,
            owner_id=by.id,
            audience_kind=audience_kind,
            audience_id=audience_id,
            level=level,
            approver_id=approver_id,
            created_by=by.id,
        )
        db.add(row)
    else:
        row.level = level
        row.approver_id = approver_id
    await db.flush()
    if kind == "connection":
        await _connection_changed(db, row)
    return row


async def _connection_changed(db: AsyncSession, s: Share) -> None:
    """A connection share was made, changed or withdrawn: waiting cards pinned to the
    connection that its level no longer allows (or that no share reaches) expire and the jobs
    waiting on them stop; the rest go to whoever answers them now."""
    from zerolag.assistant import runtime as jobs
    from zerolag.connections import approvals

    audience = await _audience(db, s)
    if audience:
        await jobs.stop_jobs_out_of_reach(db, audience)
    await approvals.reroute_connection(db, s.thing_id)


async def _share_with_person(
    db: AsyncSession, by: User, kind: str, thing_id: str, person_id: str, level: str
) -> Share:
    """Make a colleague a co-editor of an agent or a skill the caller owns (checked by
    `share`): they must be in the owner's organisation now, and an agent or a skill has at
    most ten (counting only co-editors still in it: a share to someone who left reaches
    nobody). A repeat call returns the existing share."""
    if kind not in ("agent", "skill") or level != "edit":
        raise OrgError(404, NOT_FOUND)
    if person_id == by.id or not await same_organisation(db, by.id, person_id):
        raise OrgError(422, NOT_IN_ORG)
    # One writer at a time per thing, so two adds can't both pass the cap.
    table = Project if kind == "agent" else Skill
    await db.execute(select(table.id).where(table.id == thing_id).with_for_update())
    found = await db.scalar(
        select(Share).where(
            Share.kind == kind,
            Share.thing_id == thing_id,
            Share.audience_kind == "person",
            Share.audience_id == person_id,
        )
    )
    if found is not None:
        return found
    org_id = (await service.membership(db, by.id)).org_id
    count = await db.scalar(
        select(func.count())
        .select_from(Share)
        .join(OrgMember, OrgMember.user_id == Share.audience_id)
        .where(
            Share.kind == kind,
            Share.thing_id == thing_id,
            Share.audience_kind == "person",
            OrgMember.org_id == org_id,
        )
    )
    if (count or 0) >= MAX_COEDITORS:
        raise OrgError(409, TOO_MANY_COEDITORS if kind == "agent" else TOO_MANY_SKILL_COEDITORS)
    if kind == "agent":  # only once the cap allows it: a refusal leaves them as they were
        await _end_collaboration(db, by.id, thing_id, person_id)
    row = Share(
        kind=kind,
        thing_id=thing_id,
        owner_id=by.id,
        audience_kind="person",
        audience_id=person_id,
        level="edit",
        created_by=by.id,
    )
    db.add(row)
    await db.flush()
    return row


async def _end_collaboration(
    db: AsyncSession, owner_id: str, project_id: str, person_id: str
) -> None:
    """A collaborator made a co-editor stops being one (as migration 0069 did): their row
    goes, so removing the co-editor later leaves them nothing, and their helper jobs on the
    agent stop (the threads stay the owner's history)."""
    from zerolag.assistant.runtime import stop_helper_jobs  # it imports the agent's tools
    from zerolag.sharing.models import ProjectCollaborator

    row = await db.get(ProjectCollaborator, (project_id, person_id))
    if row is None:
        return
    await db.delete(row)
    await stop_helper_jobs(db, owner_id, project_id, person_id)


async def _audience_org(db: AsyncSession, s: Share) -> str | None:
    """The organisation an admin of may withdraw the share: the audience's (for a co-editor,
    the organisation they are in now)."""
    if s.audience_kind == "organisation":
        return s.audience_id
    if s.audience_kind == "person":
        return await db.scalar(select(OrgMember.org_id).where(OrgMember.user_id == s.audience_id))
    return await db.scalar(select(Department.org_id).where(Department.id == s.audience_id))


async def withdraw(db: AsyncSession, by: User, share_id: str) -> None:
    s = await db.get(Share, share_id)
    if s is None:
        raise OrgError(404, NOT_FOUND)
    if s.owner_id != by.id:
        org_id = await _audience_org(db, s)
        admin = await db.scalar(
            select(OrgMember.user_id).where(
                OrgMember.user_id == by.id,
                OrgMember.org_id == org_id,
                OrgMember.role == "admin",
            )
        )
        if admin is None:
            raise OrgError(404, NOT_FOUND)
    audience = await _audience(db, s) if s.kind == "agent" else []
    await db.delete(s)
    await db.flush()
    if s.kind == "connection":  # the cards pinned to it, and the jobs waiting on those
        await _connection_changed(db, s)
    if s.kind == "memory":  # in the fact's history, whichever route withdrew it
        from zerolag.memory import store

        actor = "owner" if by.id == s.owner_id else "system"
        store._event(db, s.owner_id, "unshared", actor=actor, memory_id=s.thing_id)
        await db.flush()
    # Their jobs on it stop now, and the cards those wait on expire.
    if audience:
        from zerolag.assistant import runtime as jobs

        await jobs.stop_jobs_out_of_reach(db, audience)


async def leave(db: AsyncSession, by: User, thing_id: str, kind: str = "agent") -> None:
    """A co-editor gives up their own edit share of an agent or a skill (Leave); OrgError
    404 when they have none. Their jobs on an agent stop, as when the owner removes them."""
    s = await db.scalar(
        select(Share).where(
            Share.kind == kind,
            Share.thing_id == thing_id,
            Share.audience_kind == "person",
            Share.audience_id == by.id,
        )
    )
    if s is None:
        raise OrgError(404, NOT_FOUND)
    await db.delete(s)
    await db.flush()
    if kind != "agent":
        return
    from zerolag.assistant import runtime as jobs

    await jobs.stop_jobs_out_of_reach(db, [by.id])


async def _audience(db: AsyncSession, s: Share) -> list[str]:
    """Everyone the share reaches today (besides its owner)."""
    if s.audience_kind == "person":
        return [s.audience_id] if s.audience_id != s.owner_id else []
    if s.audience_kind == "organisation":
        stmt = select(OrgMember.user_id).where(OrgMember.org_id == s.audience_id)
    else:
        stmt = select(DepartmentMember.user_id).where(
            DepartmentMember.department_id == s.audience_id
        )
    return [u for u in await db.scalars(stmt) if u != s.owner_id]


async def shares_of(
    db: AsyncSession, kind: str, thing_id: str, audience_kinds: tuple[str, ...] | None = None
) -> list[Share]:
    """The thing's shares, oldest first; `audience_kinds` keeps only those audiences."""
    stmt = select(Share).where(Share.kind == kind, Share.thing_id == thing_id)
    if audience_kinds is not None:
        stmt = stmt.where(Share.audience_kind.in_(audience_kinds))
    rows = await db.scalars(stmt.order_by(Share.created_at, Share.id))
    return list(rows)
