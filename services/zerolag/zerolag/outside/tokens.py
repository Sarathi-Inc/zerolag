"""Personal tokens: the owner's own AI tools reach their AI employees (and Delegate, when the
token allows it) through Zerolag's MCP server.

A token is shown once and stored hashed, and always expires (at most MAX_EXPIRY_DAYS away). It
holds permissions over all its person's agents (their own and those shared with them, at
their level, decided per call) or the chosen ones (employees active or paused). It is the
person's own, so it doesn't need an employee's outside access switch (keys and the
per-employee addresses still do, and stay owner-only).
"""

import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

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
NOT_YOURS = "Choose agents you own or that are shared with you."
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
    owner = await db.get(User, owner_id)
    if owner is None:
        raise OutsideRefused(404, NOT_FOUND)
    if chosen and not set(chosen) <= set(await _levels(db, owner, chosen)):
        raise OutsideRefused(422, NOT_YOURS)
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
    """Whether the token may use this agent at its outside addresses (call it, or hand it
    tasks): it has `use`, and the agent is its owner's own and in its reach. Outside addresses
    stay owner-only: an agent shared with the token's person is never used here (`/v1`'s own
    calls reach it through `level`)."""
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


Level = Literal["owner", "edit", "use"]


async def _levels(
    db: AsyncSession, person: User, only: list[str] | None = None
) -> dict[str, Level]:
    """The agents the person reaches now, each at their level: their own ("owner") and those
    shared with them (`orgs.access.visible_ids`) whose owner isn't disabled. `only`: just these
    ids. Read on every call: a withdrawn share is gone at once."""
    from zerolag.orgs.access import visible_ids  # lazy: orgs imports more of the app

    own = select(Project.id).where(Project.owner_id == person.id, Project.kind == "agent")
    if only is not None:
        own = own.where(Project.id.in_(only))
    out: dict[str, Level] = dict.fromkeys(await db.scalars(own), "owner")
    shared = await visible_ids(db, person, "agent")
    if only is not None:
        shared = {i: level for i, level in shared.items() if i in only}
    if shared:
        live = await db.scalars(
            select(Project.id)
            .join(User, User.id == Project.owner_id)
            .where(
                Project.id.in_(list(shared)),
                Project.kind == "agent",
                User.disabled_at.is_(None),
            )
        )
        out.update({i: shared[i] for i in live})
    return out


async def levels(db: AsyncSession, token: PersonalToken) -> dict[str, Level]:
    """The agents in the token's reach, each at its person's level, never more: "all agents"
    is the person's own and those shared with them at call time; a list reaches only the
    agents it names that the person still reaches."""
    person = await db.get(User, token.owner_id)
    if person is None:
        return {}
    return await _levels(db, person, None if token.all_agents else list(token.project_ids or []))


async def level(db: AsyncSession, token: PersonalToken, project_id: str) -> Level | None:
    """The person's level on this agent if the token reaches it, else None."""
    if not token.all_agents and project_id not in (token.project_ids or []):
        return None
    person = await db.get(User, token.owner_id)
    if person is None:
        return None
    return (await _levels(db, person, [project_id])).get(project_id)


async def reachable_projects(
    db: AsyncSession, token: PersonalToken, *, shared: bool = True
) -> list[Project]:
    """The agents in the token's reach, oldest first: the person's own and (`shared`) those
    shared with them at any level. `shared=False`: their own only (what is the account's:
    its apps and their permissions)."""
    reach = await levels(db, token)
    ids = [i for i, lv in reach.items() if shared or lv == "owner"]
    if not ids:
        return []
    stmt = select(Project).where(Project.id.in_(ids))
    return list(await db.scalars(stmt.order_by(Project.created_at, Project.id)))


async def reachable(db: AsyncSession, token: PersonalToken) -> list[Employee]:
    """The owner's employees whose agent is in the token's reach, active or paused, oldest
    first: its own only, never one shared with its person (these are used at their outside
    addresses, which stay owner-only)."""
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
    Studio's own work), else exactly those it reaches now (`levels`: its person's own and
    those shared with them, within its list), never "every agent" of an agent's owner (none
    for a token that's gone)."""
    if token_id is None:
        return None
    token = await db.get(PersonalToken, token_id)
    if token is None:
        return set()
    return set(await levels(db, token))


async def narrowed(db: AsyncSession, token_id: str | None) -> bool:
    """Whether a personal token's work sees fewer agents than its person does: a token with a
    chosen list (or one that's gone). False with no token, and for a token for all agents."""
    if token_id is None:
        return False
    token = await db.get(PersonalToken, token_id)
    return token is None or not token.all_agents


async def add_agent(db: AsyncSession, token_id: str, project_id: str) -> None:
    """An agent the token started joins its reach (a token for all agents already has it)."""
    token = await db.scalar(
        select(PersonalToken).where(PersonalToken.id == token_id).with_for_update()
    )
    if token is not None and not token.all_agents and project_id not in token.project_ids:
        token.project_ids = [*token.project_ids, project_id]  # reassign: plain JSON column
