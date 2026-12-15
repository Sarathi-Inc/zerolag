"""Personal tokens: the owner's own AI tools reach their AI employees (and Delegate, when the
token allows it) through Zerolag's MCP server.

A token is shown once and stored hashed, and always expires (at most MAX_EXPIRY_DAYS away). It
reaches every employee of the owner's, or the chosen ones, active or paused. It is the owner's
own, so it doesn't need an employee's outside access switch (keys and the per-employee
addresses still do).
"""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.employees.models import Employee
from zerolag.outside.keys import LAST_USED_EVERY, OutsideRefused
from zerolag.outside.models import PersonalToken
from zerolag.proxy.tokens import hash_token

TOKEN_PREFIX = "zlp_"
MAX_EXPIRY_DAYS = 365
NAME_MAX = 60
MAX_EMPLOYEES = 200

BAD_TOKEN = "That token isn't valid."
NOT_FOUND = "That token wasn't found."
NOT_YOURS = "Choose AI employees you own."
BAD_EXPIRY = "Choose an expiry in the future, at most a year away."
REACHES_NOTHING = "Choose at least one AI employee, or Delegate."
TOO_MANY_EMPLOYEES = "A token can reach at most 200 AI employees by name. Choose all instead."
BAD_NAME = "Give the token a name of 1 to 60 characters on one line."


def clean_name(name: str) -> str:
    """A token's name as it is stored: one plain line (refused when empty or too long)."""
    from zerolag.outside.tasks import _one_line  # lazy: tasks may import this module

    cleaned = _one_line(name)
    if not cleaned or len(cleaned) > NAME_MAX:
        raise OutsideRefused(422, BAD_NAME)
    return cleaned


async def create(
    db: AsyncSession,
    owner_id: str,
    *,
    name: str,
    all_employees: bool,
    employee_ids: list[str],
    delegate: bool,
    expires_at: datetime,
) -> tuple[PersonalToken, str]:
    """A new token and its plaintext (shown once)."""
    name = clean_name(name)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    if expires_at <= now or expires_at > now + timedelta(days=MAX_EXPIRY_DAYS):
        raise OutsideRefused(422, BAD_EXPIRY)
    if len(employee_ids) > MAX_EMPLOYEES:
        raise OutsideRefused(422, TOO_MANY_EMPLOYEES)
    chosen = list(dict.fromkeys(employee_ids))  # once each, in order
    if not all_employees and not chosen and not delegate:
        raise OutsideRefused(422, REACHES_NOTHING)
    if chosen:
        owned = set(
            await db.scalars(
                select(Employee.id).where(Employee.owner_id == owner_id, Employee.id.in_(chosen))
            )
        )
        if owned != set(chosen):
            raise OutsideRefused(422, NOT_YOURS)
    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token = PersonalToken(
        owner_id=owner_id,
        name=name,
        token_hash=hash_token(plaintext),
        all_employees=all_employees,
        employee_ids=[] if all_employees else chosen,
        delegate=delegate,
        expires_at=expires_at,
    )
    db.add(token)
    await db.flush()
    return token, plaintext


async def revoke(db: AsyncSession, settings: Any, owner_id: str, token_id: str) -> None:
    """Revoke a token: its queued tasks end `cancelled` (no webhook). Tasks already running
    carry on."""
    from zerolag.outside import tasks  # lazy: tasks may import this module

    token = await db.scalar(
        select(PersonalToken).where(
            PersonalToken.id == token_id, PersonalToken.owner_id == owner_id
        )
    )
    if token is None:
        raise OutsideRefused(404, NOT_FOUND)
    if token.revoked_at is None:
        token.revoked_at = datetime.now(UTC)
    await tasks.cancel_queued(db, settings, token_id=token.id)


async def authenticate(db: AsyncSession, bearer: str | None, now: datetime) -> PersonalToken:
    """The live token `bearer` names. Missing, unknown, revoked and expired tokens are all
    refused with the same sentence."""
    token = None
    if bearer and bearer.startswith(TOKEN_PREFIX):
        token = await db.scalar(
            select(PersonalToken).where(
                PersonalToken.token_hash == hash_token(bearer),
                PersonalToken.revoked_at.is_(None),
                PersonalToken.expires_at > now,
            )
        )
    if token is None:
        raise OutsideRefused(401, BAD_TOKEN)
    if token.last_used_at is None or now - token.last_used_at >= LAST_USED_EVERY:
        token.last_used_at = now
    return token


async def reachable(db: AsyncSession, token: PersonalToken) -> list[Employee]:
    """The owner's employees in the token's scope, active or paused, oldest first."""
    stmt = select(Employee).where(
        Employee.owner_id == token.owner_id, Employee.status.in_(("active", "paused"))
    )
    if not token.all_employees:
        stmt = stmt.where(Employee.id.in_(token.employee_ids or []))
    return list(await db.scalars(stmt.order_by(Employee.created_at, Employee.id)))


async def authenticate_and_commit(app: Any, bearer: str | None) -> PersonalToken:
    """`authenticate` in its own session, its `last_used_at` write committed before the
    caller answers. Raises OutsideRefused (401) for a token that isn't live."""
    async with app.state.sessionmaker() as db:
        token = await authenticate(db, bearer, datetime.now(UTC))
        await db.commit()
        return token
