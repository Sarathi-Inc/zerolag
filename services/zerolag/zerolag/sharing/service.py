"""Invite links and collaborators: judging and accepting links.

No new links are made (Level 10, 2b): colleagues in the owner's organisation are added as
co-editors (`orgs.shares`), and the migration to co-editors revoked every open link. Links
and collaborators outside the owner's organisation remain from before."""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.accounts.service import hash_token
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.proxy.limits import helper_allowance, helper_spent_today
from zerolag.sharing.models import ProjectCollaborator, ProjectInviteLink, ProjectShareSettings

MAX_COLLABORATORS = 10
LINK_DAYS = 7
MAX_ALLOWANCE = Decimal(1000)
BAD_ALLOWANCE = "The helper allowance must be between $0 and $1,000."

NO_NEW_LINKS = "Invite colleagues from your organisation as co-editors instead."

MESSAGES = {
    "expired": "This invite link has expired.",
    "used": "This invite link has already been used.",
    "cancelled": "This invite link was cancelled.",
    "own": "This is your own agent.",
    "full": "This agent already has 10 collaborators.",
}


def _usd(amount: Decimal) -> str:
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def parse_allowance(value: Any) -> Decimal | None:
    """The owner's helper allowance from a request: None (or blank) for the default, else
    0-1000 dollars with at most two decimals. Raises ValueError (`BAD_ALLOWANCE`)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    # A string or a plain number; anything else (true, a list) reads as no amount.
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    text = value.strip() if isinstance(value, str) else str(value) if number else ""
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(BAD_ALLOWANCE) from None
    if not amount.is_finite() or not 0 <= amount <= MAX_ALLOWANCE:
        raise ValueError(BAD_ALLOWANCE)
    if amount != amount.quantize(Decimal("0.01")):  # more than two decimals
        raise ValueError(BAD_ALLOWANCE)
    return amount


async def set_allowance(db: AsyncSession, project_id: str, amount: Decimal | None) -> None:
    row = await db.get(ProjectShareSettings, project_id)
    if row is None:
        row = ProjectShareSettings(project_id=project_id)
        db.add(row)
    row.helper_allowance_usd = amount
    await db.flush()


async def allowance_view(
    db: AsyncSession, project_id: str, owner_id: str, settings: Settings
) -> dict:
    """The sharing payload's allowance fields: the amount, whether it is the default, and
    what collaborators have caused on the agent today."""
    row = await db.get(ProjectShareSettings, project_id)
    owner = await db.get(User, owner_id)
    return {
        "helperAllowanceUsd": _usd(await helper_allowance(db, project_id, settings)),
        "helperAllowanceIsDefault": row is None or row.helper_allowance_usd is None,
        "helperAllowanceDefaultUsd": _usd(settings.helper_allowance_usd),
        "helpersSpentTodayUsd": _usd(
            await helper_spent_today(
                db, project_id, datetime.now(UTC), owner_id=owner_id, tz=owner and owner.timezone
            )
        ),
    }


async def collaborator_count(db: AsyncSession, project_id: str) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(ProjectCollaborator)
            .where(ProjectCollaborator.project_id == project_id)
        )
    ) or 0


async def create_link(
    db: AsyncSession, project_id: str, user_id: str
) -> tuple[ProjectInviteLink, str]:
    """A link as they were made before co-editors (no route makes one now)."""
    token = secrets.token_urlsafe(32)
    link = ProjectInviteLink(
        project_id=project_id,
        token_hash=hash_token(token),
        created_by=user_id,
        expires_at=datetime.now(UTC) + timedelta(days=LINK_DAYS),
    )
    db.add(link)
    await db.flush()
    return link, token


@dataclass
class Judged:
    state: str
    link: ProjectInviteLink
    project: Project
    already: bool


async def find_link(db: AsyncSession, token: str, lock: bool = False) -> ProjectInviteLink | None:
    q = select(ProjectInviteLink).where(ProjectInviteLink.token_hash == hash_token(token))
    if lock:
        q = q.with_for_update()
    return await db.scalar(q)


async def judge(
    db: AsyncSession, link: ProjectInviteLink, user: User, lock: bool = False
) -> Judged | None:
    """The state of a link for one signed-in person; None when its agent is gone.

    `lock` locks the agent's row first, so accepts for one agent run one at a time and the
    collaborator cap and the already-a-collaborator check can't be raced.
    """
    q = select(Project).where(Project.id == link.project_id, Project.kind == "agent")
    if lock:
        q = q.with_for_update()
    project = await db.scalar(q)
    if project is None:
        return None
    owner = await db.get(User, project.owner_id)
    if owner is None or owner.disabled_at is not None:
        return None
    already = (await db.get(ProjectCollaborator, (project.id, user.id))) is not None
    if link.revoked_at is not None:
        state = "cancelled"
    elif project.owner_id == user.id:
        state = "own"
    elif already:
        state = "ok"
    elif link.used_at is not None:
        state = "used"
    elif link.expires_at <= datetime.now(UTC):
        state = "expired"
    elif await collaborator_count(db, project.id) >= MAX_COLLABORATORS:
        state = "full"
    else:
        state = "ok"
    return Judged(state, link, project, already)


async def accept(db: AsyncSession, link: ProjectInviteLink, user: User) -> Judged | None:
    """Judge a locked link and, when ok, add the collaborator and use the link up."""
    judged = await judge(db, link, user, lock=True)
    if judged is not None and judged.state == "ok" and not judged.already:
        db.add(
            ProjectCollaborator(
                project_id=judged.project.id, user_id=user.id, added_by=link.created_by
            )
        )
        link.used_by = user.id
        link.used_at = datetime.now(UTC)
        await db.flush()
    return judged
