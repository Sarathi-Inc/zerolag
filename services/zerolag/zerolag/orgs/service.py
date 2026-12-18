"""Organisation membership: personal organisations, invites, joining with your things, roles
and the last-admin rule.

Every function that counts admins first locks the organisation row (`SELECT … FOR UPDATE`),
then re-reads the memberships, so two admins acting at once can't leave none. Functions
flush but never commit; the request commits."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.accounts.service import normalize_email
from zerolag.orgs.models import Department, Organisation, OrgInvite, OrgMember

Role = Literal["admin", "member"]

INVITE_DAYS = 14
PERSONAL_ORG_NAME = "My organisation"
EVERYONE = "Everyone"

ADMIN_ONLY = "Only an organisation admin can do that."
LAST_ADMIN = "Your organisation needs at least one admin. Make someone else an admin first."
ALREADY_IN = "They're already in your organisation."
OTHERS_IN_YOURS = (
    "You can't move to another organisation while others are still in yours. "
    "Remove them or ask them to leave first."
)
INVITE_EXPIRED = "That invite has expired. Ask for a new one."
NOT_FOUND = "Not found"


class OrgError(Exception):
    """A refusal with the status and plain sentence the route returns."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


async def create_personal_org(db: AsyncSession, user: User) -> Organisation:
    """A one-person organisation: the person as admin, plus the Everyone department. Same
    shape as migration 0064's backfill."""
    now = datetime.now(UTC)
    org = Organisation(name=PERSONAL_ORG_NAME, created_at=now)
    db.add(org)
    await db.flush()
    db.add(OrgMember(org_id=org.id, user_id=user.id, role="admin", joined_at=now))
    db.add(Department(org_id=org.id, name=EVERYONE, is_default=True, created_at=now))
    await db.flush()
    return org


async def membership(db: AsyncSession, user_id: str) -> OrgMember:
    m = await db.scalar(select(OrgMember).where(OrgMember.user_id == user_id))
    if m is None:
        raise OrgError(404, NOT_FOUND)
    return m


async def _lock_orgs(db: AsyncSession, *org_ids: str) -> None:
    """Lock organisation rows in a fixed order, so two requests can't deadlock."""
    for org_id in sorted(set(org_ids)):
        await db.scalar(
            select(Organisation.id)
            .where(Organisation.id == org_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )


async def _locked_membership(db: AsyncSession, user_id: str) -> OrgMember:
    """The person's membership, read again after their organisation is locked."""
    org_id = (await membership(db, user_id)).org_id
    await _lock_orgs(db, org_id)
    m = await db.scalar(
        select(OrgMember)
        .where(OrgMember.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if m is None:
        raise OrgError(404, NOT_FOUND)
    return m


async def _admin(db: AsyncSession, by: User) -> OrgMember:
    m = await _locked_membership(db, by.id)
    if m.role != "admin":
        raise OrgError(403, ADMIN_ONLY)
    return m


async def _admin_count(db: AsyncSession, org_id: str) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(OrgMember)
            .where(OrgMember.org_id == org_id, OrgMember.role == "admin")
        )
        or 0
    )


async def _member_count(db: AsyncSession, org_id: str) -> int:
    return (
        await db.scalar(
            select(func.count()).select_from(OrgMember).where(OrgMember.org_id == org_id)
        )
        or 0
    )


def _live(inv: OrgInvite) -> bool:
    return inv.accepted_at is None and inv.revoked_at is None and inv.expires_at > datetime.now(UTC)


async def invite(db: AsyncSession, by: User, email: str, role: Role) -> OrgInvite:
    m = await _admin(db, by)
    email = normalize_email(email)
    already = await db.scalar(
        select(OrgMember.user_id)
        .join(User, User.id == OrgMember.user_id)
        .where(OrgMember.org_id == m.org_id, User.email == email)
    )
    if already is not None:
        raise OrgError(409, ALREADY_IN)
    now = datetime.now(UTC)
    pending = await db.scalars(
        select(OrgInvite).where(
            OrgInvite.org_id == m.org_id,
            OrgInvite.email == email,
            OrgInvite.accepted_at.is_(None),
            OrgInvite.revoked_at.is_(None),
        )
    )
    for old in pending:
        old.revoked_at = now
    inv = OrgInvite(
        org_id=m.org_id,
        email=email,
        role=role,
        invited_by=by.id,
        created_at=now,
        expires_at=now + timedelta(days=INVITE_DAYS),
    )
    db.add(inv)
    await db.flush()
    return inv


async def pending_invites_for(db: AsyncSession, user: User) -> list[OrgInvite]:
    rows = await db.scalars(
        select(OrgInvite)
        .where(
            OrgInvite.email == normalize_email(user.email),
            OrgInvite.accepted_at.is_(None),
            OrgInvite.revoked_at.is_(None),
            OrgInvite.expires_at > datetime.now(UTC),
        )
        .order_by(OrgInvite.created_at)
    )
    return list(rows)


async def _my_invite(db: AsyncSession, user: User, invite_id: str) -> OrgInvite:
    """The invite, only if it was sent to this person's email; anyone else gets 404."""
    inv = await db.get(OrgInvite, invite_id)
    if inv is None or inv.email != normalize_email(user.email):
        raise OrgError(404, NOT_FOUND)
    return inv


async def accept(db: AsyncSession, user: User, invite_id: str) -> OrgMember:
    inv = await _my_invite(db, user, invite_id)
    current = await membership(db, user.id)
    await _lock_orgs(db, current.org_id, inv.org_id)
    await db.refresh(inv)
    if not _live(inv):
        raise OrgError(410, INVITE_EXPIRED)
    current = await _locked_membership(db, user.id)
    if current.org_id == inv.org_id:
        raise OrgError(409, ALREADY_IN)
    if await _member_count(db, current.org_id) > 1:
        raise OrgError(409, OTHERS_IN_YOURS)
    # The old organisation is the person's own, empty of anyone else: it goes (cascade). The
    # things they own hang off the user, not the organisation, so nothing else changes.
    await db.delete(current)
    await db.flush()
    await db.execute(delete(Organisation).where(Organisation.id == current.org_id))
    member = OrgMember(
        org_id=inv.org_id, user_id=user.id, role=inv.role, joined_at=datetime.now(UTC)
    )
    db.add(member)
    inv.accepted_at = datetime.now(UTC)
    await db.flush()
    return member


async def decline(db: AsyncSession, user: User, invite_id: str) -> None:
    inv = await _my_invite(db, user, invite_id)
    if inv.accepted_at is None and inv.revoked_at is None:
        inv.revoked_at = datetime.now(UTC)
        await db.flush()


async def revoke_invite(db: AsyncSession, by: User, invite_id: str) -> None:
    m = await _admin(db, by)
    inv = await db.get(OrgInvite, invite_id)
    if inv is None or inv.org_id != m.org_id:
        raise OrgError(404, NOT_FOUND)
    if inv.accepted_at is None and inv.revoked_at is None:
        inv.revoked_at = datetime.now(UTC)
        await db.flush()


async def set_role(db: AsyncSession, by: User, user_id: str, role: Role) -> OrgMember:
    me = await _admin(db, by)
    target = await db.scalar(
        select(OrgMember)
        .where(OrgMember.org_id == me.org_id, OrgMember.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if target is None:
        raise OrgError(404, NOT_FOUND)
    if target.role == "admin" and role != "admin" and await _admin_count(db, me.org_id) <= 1:
        raise OrgError(409, LAST_ADMIN)
    target.role = role
    await db.flush()
    return target


async def _take_out(db: AsyncSession, org_id: str, target: OrgMember) -> None:
    """Move a member out into a fresh personal organisation, last-admin rule applied. The
    caller holds the organisation lock."""
    if target.role == "admin" and await _admin_count(db, org_id) <= 1:
        raise OrgError(409, LAST_ADMIN)
    user = await db.get(User, target.user_id)
    await db.delete(target)
    await db.flush()
    await create_personal_org(db, user)


async def remove_member(db: AsyncSession, by: User, user_id: str) -> None:
    me = await _admin(db, by)
    target = await db.scalar(
        select(OrgMember)
        .where(OrgMember.org_id == me.org_id, OrgMember.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if target is None:
        raise OrgError(404, NOT_FOUND)
    await _take_out(db, me.org_id, target)


async def leave(db: AsyncSession, user: User) -> None:
    me = await _locked_membership(db, user.id)
    await _take_out(db, me.org_id, me)
