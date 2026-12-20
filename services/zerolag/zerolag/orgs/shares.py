"""Sharing a thing you own with your organisation or one of its departments. Who a share
reaches is decided in `orgs.access`; this module only creates, lists and withdraws them."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.orgs import service
from zerolag.orgs.models import Department, DepartmentMember, OrgMember, Share
from zerolag.orgs.service import NOT_FOUND, OrgError
from zerolag.skills.models import Skill


async def _owns(db: AsyncSession, by: User, kind: str, thing_id: str) -> bool:
    if kind == "agent":
        p = await db.get(Project, thing_id)
        return p is not None and p.kind == "agent" and p.owner_id == by.id
    if kind == "skill":
        s = await db.get(Skill, thing_id)
        return s is not None and s.owner_id == by.id
    return False


async def share(
    db: AsyncSession,
    by: User,
    kind: str,
    thing_id: str,
    audience_kind: str,
    audience_id: str,
    level: str = "use",
) -> Share:
    if level not in ("use", "edit") or not await _owns(db, by, kind, thing_id):
        raise OrgError(404, NOT_FOUND)
    m = await service.membership(db, by.id)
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
            created_by=by.id,
        )
        db.add(row)
    else:
        row.level = level
    await db.flush()
    return row


async def _audience_org(db: AsyncSession, s: Share) -> str | None:
    if s.audience_kind == "organisation":
        return s.audience_id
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
    if audience:  # their jobs on it stop now, and the cards those wait on expire
        from zerolag.assistant import runtime as jobs

        await jobs.stop_jobs_out_of_reach(db, audience)


async def _audience(db: AsyncSession, s: Share) -> list[str]:
    """Everyone the share reaches today (besides its owner)."""
    if s.audience_kind == "organisation":
        stmt = select(OrgMember.user_id).where(OrgMember.org_id == s.audience_id)
    else:
        stmt = select(DepartmentMember.user_id).where(
            DepartmentMember.department_id == s.audience_id
        )
    return [u for u in await db.scalars(stmt) if u != s.owner_id]


async def shares_of(db: AsyncSession, kind: str, thing_id: str) -> list[Share]:
    rows = await db.scalars(
        select(Share)
        .where(Share.kind == kind, Share.thing_id == thing_id)
        .order_by(Share.created_at, Share.id)
    )
    return list(rows)
