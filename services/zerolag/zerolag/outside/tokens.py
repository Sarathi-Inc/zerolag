"""Personal tokens: the owner's own AI tools reach their AI employees (and Delegate, when the
token allows it) through Zerolag's MCP server.

A token is shown once and stored hashed, and always expires (at most MAX_EXPIRY_DAYS away). It
holds permissions over every agent of the owner's, or the chosen ones (employees active or
paused). It is the owner's
own, so it doesn't need an employee's outside access switch (keys and the per-employee
addresses still do).
"""

import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.employees.models import Employee
from zerolag.outside.keys import LAST_USED_EVERY, OutsideRefused
from zerolag.outside.models import PersonalToken
from zerolag.outside.permissions import has, normalise
from zerolag.proxy.tokens import hash_token

TOKEN_PREFIX = "zlp_"
MAX_EXPIRY_DAYS = 365
NAME_MAX = 60
MAX_AGENTS = 200
MIN_CAP = Decimal("0.50")

BAD_TOKEN = "That token isn't valid."
NOT_FOUND = "That token wasn't found."
NOT_YOURS = "Choose agents you own."
BAD_EXPIRY = "Choose an expiry in the future, at most a year away."
TOO_MANY_AGENTS = "A token can reach at most 200 agents by name. Choose all instead."
BAD_CAP = "Choose a daily spending cap from $0.50 up to your own daily cap."
BAD_NAME = "Give the token a name of 1 to 60 characters on one line."
REQUESTER_GONE = "The token that asked for this one was revoked or has expired."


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
    permissions: list[str],
    all_agents: bool,
    project_ids: list[str],
    daily_cap_usd: Decimal,
    confirm_risky: bool,
    expires_at: datetime,
    settings: Settings | None = None,
) -> tuple[PersonalToken, str]:
    """A new token and its plaintext (shown once)."""
    from zerolag.proxy.limits import effective_cap  # lazy: keeps this module light

    name = clean_name(name)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    if expires_at <= now or expires_at > now + timedelta(days=MAX_EXPIRY_DAYS):
        raise OutsideRefused(422, BAD_EXPIRY)
    granted = normalise(permissions)
    if len(project_ids) > MAX_AGENTS:
        raise OutsideRefused(422, TOO_MANY_AGENTS)
    chosen = list(dict.fromkeys(project_ids))  # once each, in order
    if chosen:
        owned = set(
            await db.scalars(
                select(Project.id).where(
                    Project.owner_id == owner_id,
                    Project.kind == "agent",
                    Project.id.in_(chosen),
                )
            )
        )
        if owned != set(chosen):
            raise OutsideRefused(422, NOT_YOURS)
    owner = await db.get(User, owner_id)
    if owner is None:
        raise OutsideRefused(404, NOT_FOUND)
    cap = Decimal(daily_cap_usd)
    if not cap.is_finite() or cap < MIN_CAP or cap > effective_cap(owner, settings or Settings()):
        raise OutsideRefused(422, BAD_CAP)
    cap = cap.quantize(Decimal("0.01"))
    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token = PersonalToken(
        owner_id=owner_id,
        name=name,
        token_hash=hash_token(plaintext),
        permissions=granted,
        all_agents=all_agents,
        project_ids=[] if all_agents else chosen,
        daily_cap_usd=cap,
        confirm_risky=confirm_risky,
        expires_at=expires_at,
    )
    db.add(token)
    await db.flush()
    return token, plaintext


async def create_use_token(
    db: AsyncSession,
    owner_id: str,
    *,
    project_id: str,
    name: str,
    daily_cap_usd: Decimal,
    expires_at: datetime,
    requested_by_id: str,
    approve: bool = False,
    settings: Settings | None = None,
) -> tuple[PersonalToken, str]:
    """A use token for a backend (`use`, plus `approve` when asked; the one agent), made when
    the owner approves `requested_by_id`'s request, and its plaintext. Its cap is at most the
    asking token's; its expiry at most a year away (as every token's). Revoking the asking
    token later leaves this one live."""
    requester = await db.get(PersonalToken, requested_by_id)
    if (
        requester is None
        or requester.owner_id != owner_id
        or requester.revoked_at is not None
        or requester.expires_at <= datetime.now(UTC)
    ):
        raise OutsideRefused(409, REQUESTER_GONE)
    if Decimal(daily_cap_usd) > requester.daily_cap_usd:
        raise OutsideRefused(422, BAD_CAP)
    token, plaintext = await create(
        db,
        owner_id,
        name=name,
        permissions=["use", "approve"] if approve else ["use"],
        all_agents=False,
        project_ids=[project_id],
        daily_cap_usd=daily_cap_usd,
        confirm_risky=True,
        expires_at=expires_at,
        settings=settings,
    )
    token.requested_by_id = requester.id
    await db.flush()
    return token, plaintext


async def revoke(db: AsyncSession, settings: Any, owner_id: str, token_id: str) -> None:
    """Revoke a token: its queued tasks end `cancelled` (no webhook), its pending
    confirmation requests `declined` and its queued builder turns `failed`, all in the
    caller's transaction. Tasks and turns already running carry on, and use tokens it asked
    for stay live (they may serve a backend). The token's row is
    locked first: a request or a turn being made meanwhile (`still_live`) waits, then is
    refused."""
    from zerolag.builder import turns  # lazy: import cycles
    from zerolag.builder.models import BuilderTurn
    from zerolag.outside import tasks
    from zerolag.public_api import requests

    token = await db.scalar(
        select(PersonalToken)
        .where(PersonalToken.id == token_id, PersonalToken.owner_id == owner_id)
        .with_for_update()
    )
    if token is None:
        raise OutsideRefused(404, NOT_FOUND)
    if token.revoked_at is None:
        token.revoked_at = datetime.now(UTC)
    await tasks.cancel_queued(db, settings, token_id=token.id)
    await requests.decline_for_token(db, token.id)
    await db.execute(
        update(BuilderTurn)
        .where(BuilderTurn.token_id == token.id, BuilderTurn.status == "queued")
        .values(status="failed", error=turns.STOPPED, ended_at=datetime.now(UTC))
    )


async def still_live(db: AsyncSession, token_id: str) -> None:
    """Lock the token's row (the lock `revoke` takes) and refuse with the bad-token sentence
    when it was revoked since the call began: a request or a turn made after a revoke never
    stays. Held until the caller's transaction ends."""
    revoked = await db.execute(
        select(PersonalToken.revoked_at).where(PersonalToken.id == token_id).with_for_update()
    )
    row = revoked.first()
    if row is None or row[0] is not None:
        raise OutsideRefused(401, BAD_TOKEN)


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


def can_use(token: PersonalToken, owner_id: str, project_id: str) -> bool:
    """Whether the token may use this agent (call it, or hand it tasks): it has `use`, and the
    agent is its owner's own and in its reach."""
    return (
        has(token, "use")
        and token.owner_id == owner_id
        and (token.all_agents or project_id in (token.project_ids or []))
    )


async def owner_live(db: AsyncSession, token: PersonalToken) -> None:
    """Refuses (401, the bad-token sentence) a token whose owner is gone or disabled."""
    owner = await db.get(User, token.owner_id)
    if owner is None or owner.disabled_at is not None:
        raise OutsideRefused(401, BAD_TOKEN)


async def reachable_projects(db: AsyncSession, token: PersonalToken) -> list[Project]:
    """The owner's own agents in the token's reach (never ones shared with the owner),
    oldest first."""
    stmt = select(Project).where(Project.owner_id == token.owner_id, Project.kind == "agent")
    if not token.all_agents:
        stmt = stmt.where(Project.id.in_(token.project_ids or []))
    return list(await db.scalars(stmt.order_by(Project.created_at, Project.id)))


async def reachable(db: AsyncSession, token: PersonalToken) -> list[Employee]:
    """The owner's employees whose agent is in the token's reach, active or paused, oldest
    first."""
    stmt = select(Employee).where(
        Employee.owner_id == token.owner_id, Employee.status.in_(("active", "paused"))
    )
    if not token.all_agents:
        stmt = stmt.where(Employee.project_id.in_(token.project_ids or []))
    return list(await db.scalars(stmt.order_by(Employee.created_at, Employee.id)))


async def authenticate_and_commit(app: Any, bearer: str | None) -> PersonalToken:
    """`authenticate` in its own session, its `last_used_at` write committed before the
    caller answers. Raises OutsideRefused (401) for a token that isn't live."""
    async with app.state.sessionmaker() as db:
        token = await authenticate(db, bearer, datetime.now(UTC))
        await db.commit()
        return token


async def limited_reach(db: AsyncSession, token_id: str | None) -> set[str] | None:
    """The agents a personal token's work may see and use: None when there is no token (the
    Studio's own work) or it reaches all agents, else its chosen agents (none for a token
    that's gone)."""
    if token_id is None:
        return None
    token = await db.get(PersonalToken, token_id)
    if token is None:
        return set()
    return None if token.all_agents else set(token.project_ids or [])


async def add_agent(db: AsyncSession, token_id: str, project_id: str) -> None:
    """An agent the token started joins its reach (a token for all agents already has it)."""
    token = await db.scalar(
        select(PersonalToken).where(PersonalToken.id == token_id).with_for_update()
    )
    if token is not None and not token.all_agents and project_id not in token.project_ids:
        token.project_ids = [*token.project_ids, project_id]  # reassign: plain JSON column
