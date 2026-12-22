"""Organisation membership: personal organisations, invites, joining with your things, roles
and the last-admin rule.

Every function that counts admins first locks the organisation row (`SELECT … FOR UPDATE`),
then re-reads the memberships, so two admins acting at once can't leave none. Functions
flush but never commit; the request commits."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.accounts.service import normalize_email
from zerolag.config import Settings
from zerolag.knowledge.models import KbEditor, KbGroup
from zerolag.orgs.models import Department, DepartmentMember, Organisation, OrgInvite, OrgMember
from zerolag_knowledge.models import KnowledgeBase

Role = Literal["admin", "member"]

INVITE_DAYS = 14
# At most this many invites created per organisation in a rolling 24 hours.
INVITES_PER_DAY = 20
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
DUPLICATE_DEPARTMENT = "There's already a department with that name."
EVERYONE_FIXED = (
    "Everyone always includes the whole organisation, so it can't be renamed or removed."
)
NOT_IN_ORG = "Everyone here must be in your organisation."
DEPARTMENT_HAS_COLLECTIONS = "This department still has collections. Delete them first."
BAD_DEPARTMENT_NAME = "A department name must be 1 to 60 characters."
BAD_ORG_NAME = "An organisation name must be 1 to 80 characters."
NOT_FOUND = "Not found"
INVITES_LIMIT = f"Your organisation has sent {INVITES_PER_DAY} invites today. Try again tomorrow."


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
    org = Organisation(name=PERSONAL_ORG_NAME, created_at=now, timezone=user.timezone)
    db.add(org)
    await db.flush()
    db.add(OrgMember(org_id=org.id, user_id=user.id, role="admin", joined_at=now))
    db.add(Department(org_id=org.id, name=EVERYONE, is_default=True, created_at=now))
    await db.flush()
    return org


async def rename_organisation(db: AsyncSession, by: User, name: str) -> Organisation:
    m = await _admin(db, by)
    name = name.strip()
    if not 1 <= len(name) <= 80:
        raise OrgError(422, BAD_ORG_NAME)
    org = await db.get(Organisation, m.org_id)
    org.name = name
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
    """The person's membership, read again after their organisation is locked. If they moved
    to another organisation in between, lock that one and read again, until it holds still."""
    org_id = (await membership(db, user_id)).org_id
    while True:
        await _lock_orgs(db, org_id)
        m = await db.scalar(
            select(OrgMember)
            .where(OrgMember.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        if m is None:
            raise OrgError(404, NOT_FOUND)
        if m.org_id == org_id:
            return m
        org_id = m.org_id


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
    # The organisation row is locked (`_admin`), so two invites at once count each other.
    sent = await db.scalar(
        select(func.count())
        .select_from(OrgInvite)
        .where(OrgInvite.org_id == m.org_id, OrgInvite.created_at > now - timedelta(hours=24))
    )
    if (sent or 0) >= INVITES_PER_DAY:
        raise OrgError(429, INVITES_LIMIT)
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


def share_ceiling(org: Organisation, default_cap: Decimal, person: User | None = None) -> Decimal:
    """The most an organisation admin may set a share to: the organisation's daily total when
    Zerolag set one, else the platform's default daily cap, and, for a person, never above the
    ceiling the platform admin gave them (`users.max_share_usd`). So no admin, including a
    one-person organisation's own, can lift a share past what Zerolag allows."""
    ceiling = org.daily_cap_usd if org.daily_cap_usd is not None else default_cap
    if person is not None and person.max_share_usd is not None:
        ceiling = min(ceiling, person.max_share_usd)
    return ceiling


def share_too_high(ceiling: Decimal) -> str:
    return f"A share can't be more than ${ceiling:.2f}. Zerolag sets your organisation's totals."


async def set_share(
    db: AsyncSession, by: User, user_id: str, cap: Decimal | None, default_cap: Decimal
) -> User:
    """An organisation admin sets a member's daily share (`users.daily_cap_usd`), up to
    `share_ceiling`, or clears it back to the default (None) when the default is within it.
    Someone outside the admin's organisation is a 404."""
    m = await _admin(db, by)
    target = await db.scalar(
        select(OrgMember).where(OrgMember.org_id == m.org_id, OrgMember.user_id == user_id)
    )
    if target is None:
        raise OrgError(404, NOT_FOUND)
    person = await db.get(User, user_id)
    ceiling = share_ceiling(await db.get(Organisation, m.org_id), default_cap, person)
    if (cap if cap is not None else default_cap) > ceiling:
        raise OrgError(400, share_too_high(ceiling))
    person.daily_cap_usd = cap
    await db.flush()
    return person


async def clamp_shares(db: AsyncSession, org: Organisation, default_cap: Decimal) -> None:
    """After an organisation's daily total is lowered or cleared: every member's share above
    their new ceiling comes down to it (a default share too, when the default is above it).
    Shares within it stay as they are."""
    people = await db.scalars(
        select(User).join(OrgMember, OrgMember.user_id == User.id).where(OrgMember.org_id == org.id)
    )
    for person in people:
        ceiling = share_ceiling(org, default_cap, person)
        share = person.daily_cap_usd if person.daily_cap_usd is not None else default_cap
        if share > ceiling:
            person.daily_cap_usd = ceiling
    await db.flush()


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


async def accept(
    db: AsyncSession, user: User, invite_id: str, default_cap: Decimal | None = None
) -> OrgMember:
    """`default_cap` is the platform's default daily cap (the settings' when not given): a
    total cleared here clamps shares to it."""
    if default_cap is None:
        default_cap = Settings.model_fields["default_daily_cap_usd"].default
    inv = await _my_invite(db, user, invite_id)
    current = await membership(db, user.id)
    await _lock_orgs(db, current.org_id, inv.org_id)
    # Read again under the lock; a concurrent move elsewhere may have deleted the organisation
    # and, with it, the invite.
    inv = await db.scalar(
        select(OrgInvite).where(OrgInvite.id == invite_id).execution_options(populate_existing=True)
    )
    if inv is None or not _live(inv):
        raise OrgError(410, INVITE_EXPIRED)
    current = await _locked_membership(db, user.id)
    # Only the locked organisation may be left: if they moved again, the lock above followed.
    if current.org_id == inv.org_id:
        raise OrgError(409, ALREADY_IN)
    if await _member_count(db, current.org_id) > 1:
        raise OrgError(409, OTHERS_IN_YOURS)
    # The old organisation is the person's own, empty of anyone else: it goes (cascade). The
    # things they own hang off the user, not the organisation, so nothing else changes.
    await _drop_department_rows(db, user.id)
    await db.delete(current)
    await db.flush()
    await db.execute(delete(Organisation).where(Organisation.id == current.org_id))
    if await _member_count(db, inv.org_id) == 1:
        # A one-person organisation's totals were its member's own caps (migration 0083):
        # shared by two they'd hold the joiner to the first person's spend. No organisation
        # limit until the platform admin sets one.
        org = await db.get(Organisation, inv.org_id)
        org.daily_cap_usd = None
        org.monthly_cap_usd = None
    else:
        org = None
    member = OrgMember(
        org_id=inv.org_id, user_id=user.id, role=inv.role, joined_at=datetime.now(UTC)
    )
    db.add(member)
    inv.accepted_at = datetime.now(UTC)
    await db.flush()
    if org is not None:
        await clamp_shares(db, org, default_cap)
    await _stop_out_of_reach(db, [user.id])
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


async def _drop_department_rows(db: AsyncSession, user_id: str) -> None:
    await db.execute(delete(DepartmentMember).where(DepartmentMember.user_id == user_id))


async def _drop_editor_rows(db: AsyncSession, org_id: str, user_id: str) -> None:
    """The member stops editing the organisation's collections: its group ones, and the
    personal ones of people in it. A group collection whose last editor this was keeps its
    readers; an admin names new editors."""
    group = select(KbGroup.kb_id).where(KbGroup.org_id == org_id)
    personal = select(KnowledgeBase.id).where(
        KnowledgeBase.account_id.in_(select(OrgMember.user_id).where(OrgMember.org_id == org_id))
    )
    await db.execute(
        delete(KbEditor).where(
            KbEditor.user_id == user_id,
            KbEditor.kb_id.in_(group) | KbEditor.kb_id.in_(personal),
        )
    )


async def _take_out(db: AsyncSession, org_id: str, target: OrgMember) -> None:
    """Move a member out into a fresh personal organisation, last-admin rule applied. The
    caller holds the organisation lock. They stop editing its collections (`_drop_editor_rows`),
    in the same transaction."""
    if target.role == "admin" and await _admin_count(db, org_id) <= 1:
        raise OrgError(409, LAST_ADMIN)
    user = await db.get(User, target.user_id)
    # Those left behind: what the member shared reaches none of them any more.
    others = await _members(db, org_id)
    await _drop_department_rows(db, target.user_id)
    await _drop_editor_rows(db, org_id, target.user_id)
    await db.delete(target)
    await db.flush()
    await create_personal_org(db, user)
    # Cards routed to them as a shared connection's approver go to each connection's owner.
    from zerolag.connections.approvals import reroute_from

    await reroute_from(db, target.user_id)
    await _stop_out_of_reach(db, others)


async def _members(db: AsyncSession, org_id: str) -> list[str]:
    return list(await db.scalars(select(OrgMember.user_id).where(OrgMember.org_id == org_id)))


async def _stop_out_of_reach(db: AsyncSession, people: list[str]) -> None:
    """After a membership change (flushed, under the organisation lock): these people's jobs
    on AI employees they no longer reach stop, and the cards those jobs wait on expire."""
    from zerolag.assistant import runtime as jobs

    await jobs.stop_jobs_out_of_reach(db, people)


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


def _clean_name(name: str) -> str:
    name = name.strip()
    if not 1 <= len(name) <= 60:
        raise OrgError(422, BAD_DEPARTMENT_NAME)
    return name


async def _name_taken(
    db: AsyncSession, org_id: str, name: str, except_id: str | None = None
) -> bool:
    q = select(Department.id).where(
        Department.org_id == org_id, func.lower(Department.name) == name.lower()
    )
    if except_id is not None:
        q = q.where(Department.id != except_id)
    return await db.scalar(q) is not None


async def _department(db: AsyncSession, org_id: str, department_id: str) -> Department:
    d = await db.get(Department, department_id)
    if d is None or d.org_id != org_id:
        raise OrgError(404, NOT_FOUND)
    return d


async def create_department(db: AsyncSession, by: User, name: str) -> Department:
    m = await _admin(db, by)
    name = _clean_name(name)
    if await _name_taken(db, m.org_id, name):
        raise OrgError(409, DUPLICATE_DEPARTMENT)
    d = Department(org_id=m.org_id, name=name, is_default=False, created_at=datetime.now(UTC))
    db.add(d)
    await db.flush()
    return d


async def rename_department(
    db: AsyncSession, by: User, department_id: str, name: str
) -> Department:
    m = await _admin(db, by)
    d = await _department(db, m.org_id, department_id)
    if d.is_default:
        raise OrgError(409, EVERYONE_FIXED)
    name = _clean_name(name)
    if await _name_taken(db, m.org_id, name, except_id=d.id):
        raise OrgError(409, DUPLICATE_DEPARTMENT)
    d.name = name
    await db.flush()
    return d


async def delete_department(db: AsyncSession, by: User, department_id: str) -> None:
    """Remove a department. One that still has collections is refused: they belong to the
    department, so they're deleted first (by an editor or an admin), and nothing about them
    changes here."""
    m = await _admin(db, by)
    d = await _department(db, m.org_id, department_id)
    if d.is_default:
        raise OrgError(409, EVERYONE_FIXED)
    has = await db.scalar(
        select(KbGroup.kb_id)
        .where(KbGroup.department_id == d.id, KbGroup.org_id == m.org_id)
        .limit(1)
    )
    if has is not None:
        raise OrgError(409, DEPARTMENT_HAS_COLLECTIONS)
    were = await _department_members(db, d.id)
    await db.delete(d)
    await db.flush()
    await _stop_out_of_reach(db, were)


async def set_department_members(
    db: AsyncSession, by: User, department_id: str, user_ids: list[str]
) -> list[str]:
    m = await _admin(db, by)
    d = await _department(db, m.org_id, department_id)
    if d.is_default:
        raise OrgError(409, EVERYONE_FIXED)
    wanted = list(dict.fromkeys(user_ids))
    in_org = set(
        await db.scalars(
            select(OrgMember.user_id).where(
                OrgMember.org_id == m.org_id, OrgMember.user_id.in_(wanted)
            )
        )
    )
    if in_org != set(wanted):
        raise OrgError(422, NOT_IN_ORG)
    were = await _department_members(db, d.id)
    await db.execute(delete(DepartmentMember).where(DepartmentMember.department_id == d.id))
    for uid in wanted:
        db.add(DepartmentMember(department_id=d.id, user_id=uid))
    gone = [u for u in were if u not in wanted]
    if gone:  # they stop editing its collections now; rejoining doesn't make them editors
        await db.execute(
            delete(KbEditor).where(
                KbEditor.user_id.in_(gone),
                KbEditor.kb_id.in_(select(KbGroup.kb_id).where(KbGroup.department_id == d.id)),
            )
        )
    await db.flush()
    await _stop_out_of_reach(db, gone)
    return wanted


async def _department_members(db: AsyncSession, department_id: str) -> list[str]:
    return list(
        await db.scalars(
            select(DepartmentMember.user_id).where(DepartmentMember.department_id == department_id)
        )
    )


async def departments_of(db: AsyncSession, user_id: str) -> list[Department]:
    """Everyone, then the departments the person is in, by name."""
    m = await membership(db, user_id)
    rows = await db.scalars(
        select(Department)
        .outerjoin(
            DepartmentMember,
            (DepartmentMember.department_id == Department.id)
            & (DepartmentMember.user_id == user_id),
        )
        .where(
            Department.org_id == m.org_id,
            Department.is_default | (DepartmentMember.user_id == user_id),
        )
        .order_by(Department.is_default.desc(), func.lower(Department.name))
    )
    return list(rows)
