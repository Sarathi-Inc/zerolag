from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import Invite, User
from zerolag.accounts.service import normalize_email
from zerolag.config import Settings


async def signup_allowed(db: AsyncSession, settings: Settings, email: str) -> bool:
    """Founding admins and invited emails may sign up. With no invites at all, no founding
    admins and a blank SIGNUP_EMAILS, sign-up is open."""
    email = normalize_email(email)
    if email in settings.founding_admins():
        return True
    invite = await db.get(Invite, email)
    if invite is not None and invite.removed_at is None:
        return True
    if settings.founding_admins() or settings.signup_emails.strip():
        return False
    return (await db.scalar(select(func.count()).select_from(Invite)) or 0) == 0


async def seed_invites(db: AsyncSession, settings: Settings) -> int:
    """Add each SIGNUP_EMAILS address that has no invite row yet (removed ones stay removed)."""
    emails = {normalize_email(e) for e in settings.signup_emails.split(",") if e.strip()}
    added = 0
    for email in sorted(emails):
        result = await db.execute(
            insert(Invite).values(email=email).on_conflict_do_nothing(index_elements=["email"])
        )
        added += result.rowcount or 0
    return added


async def add_invite(db: AsyncSession, email: str, by: User) -> Invite:
    """Invite `email`; a removed invite is revived, an active one is left as it is. A single
    INSERT ... ON CONFLICT, so two concurrent adds of one new email can't collide."""
    email = normalize_email(email)
    stmt = insert(Invite).values(email=email, invited_by=by.id, created_at=datetime.now(UTC))
    stmt = stmt.on_conflict_do_update(
        index_elements=["email"],
        set_={"removed_at": None, "invited_by": by.id, "created_at": stmt.excluded.created_at},
        where=Invite.removed_at.is_not(None),
    )
    await db.execute(stmt)
    row = await db.scalars(
        select(Invite).where(Invite.email == email).execution_options(populate_existing=True)
    )
    return row.one()


async def remove_invite(db: AsyncSession, email: str) -> bool:
    invite = await db.get(Invite, normalize_email(email))
    if invite is None or invite.removed_at is not None:
        return False
    invite.removed_at = datetime.now(UTC)
    await db.flush()
    return True


async def list_invites(db: AsyncSession) -> list[dict]:
    rows = await db.execute(
        select(Invite, User.email)
        .outerjoin(User, User.id == Invite.invited_by)
        .where(Invite.removed_at.is_(None))
        .order_by(Invite.created_at, Invite.email)
    )
    pairs = rows.all()
    signed = set(
        await db.scalars(select(User.email).where(User.email.in_([i.email for i, _ in pairs])))
    )
    return [
        {
            "email": i.email,
            "invited_at": i.created_at,
            "invited_by": by,
            "signed_up": i.email in signed,
        }
        for i, by in pairs
    ]
