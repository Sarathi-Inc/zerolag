from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import AGENT_PURPOSES, SHARE_PURPOSES, ModelToken
from zerolag.tools.models import ToolEvent

_QUANTUM = Decimal("0.000001")


def effective_cap(user: User, settings: Settings) -> Decimal:
    if user.daily_cap_usd is not None:
        return user.daily_cap_usd
    return settings.default_daily_cap_usd


def monthly_cap(user: User, settings: Settings) -> Decimal | None:
    """The monthly spend limit, or None when there is none."""
    if user.monthly_cap_usd is not None:
        return user.monthly_cap_usd
    return settings.default_monthly_cap_usd


def cap_sentence(cap: Decimal) -> str:
    """The daily-cap refusal, the same for the model and the tool gateway."""
    return f"Daily spend limit of ${cap:.2f} reached. It resets at 00:00 UTC."


def agent_cap(cap: Decimal, settings: Settings) -> Decimal:
    """The part of the daily cap deployed agents may use."""
    return (cap * settings.agent_share_of_cap).quantize(Decimal("0.01"))


def agent_cap_sentence(cap: Decimal) -> str:
    return (
        f"Today's spend limit for deployed agents (${cap:.2f}) is reached. It resets at 00:00 UTC."
    )


async def spent_today(db: AsyncSession, owner_id: str, now: datetime) -> Decimal:
    """Model plus tool spend since 00:00 UTC; both count toward the one daily cap."""
    now = now.astimezone(UTC)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0)).where(
                table.owner_id == owner_id,
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def agent_spent_today(db: AsyncSession, owner_id: str, now: datetime) -> Decimal:
    """Model plus tool spend since 00:00 UTC from deployed agents' and AI employees' tokens."""
    now = now.astimezone(UTC)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0))
            .select_from(table)
            .join(ModelToken, ModelToken.id == table.token_id)
            .where(
                table.owner_id == owner_id,
                ModelToken.purpose.in_(SHARE_PURPOSES),
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def spend_refusal(
    db: AsyncSession, token: ModelToken, user: User, settings: Settings, now: datetime
) -> str | None:
    """The refusal sentence if this token may not spend more today, else None.
    The total cap is checked first, then the agent share for agent tokens."""
    cap = effective_cap(user, settings)
    if await spent_today(db, token.owner_id, now) >= cap:
        return cap_sentence(cap)
    if token.purpose in SHARE_PURPOSES:
        share = agent_cap(cap, settings)
        if await agent_spent_today(db, token.owner_id, now) >= share:
            return agent_cap_sentence(share)
    return None


async def requests_last_minute(db: AsyncSession, agent_id: str, now: datetime) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(UsageEvent)
        .join(ModelToken, ModelToken.id == UsageEvent.token_id)
        .where(
            UsageEvent.agent_id == agent_id,
            # test sessions share the id but not the limit
            ModelToken.purpose.in_(AGENT_PURPOSES),
            UsageEvent.created_at > now - timedelta(seconds=60),
        )
    )
    return int(count or 0)


async def tool_calls_in_run(db: AsyncSession, token_id: str, run_id: str) -> int:
    """Tool calls that ran (refusals aside) for this token and run id."""
    count = await db.scalar(
        select(func.count())
        .select_from(ToolEvent)
        .where(
            ToolEvent.token_id == token_id,
            ToolEvent.run_id == run_id,
            ToolEvent.status != "refused",
        )
    )
    return int(count or 0)


# Both paths to the knowledge search (POST /knowledge/search and the knowledge_search tool)
# count against one budget, separate from the tool gateway's.
KNOWLEDGE_TOOLS = ("knowledge", "knowledge_search")
KNOWLEDGE_MINUTE_LIMIT = 120


async def knowledge_calls_last_minute(db: AsyncSession, owner_id: str, agent_id: str) -> int:
    """Knowledge searches that ran in the last 60 s for one agent, over both paths and all
    of its tokens. Refusals don't count."""
    return int(
        await db.scalar(
            select(func.count())
            .select_from(ToolEvent)
            .where(
                ToolEvent.owner_id == owner_id,
                ToolEvent.agent_id == agent_id,
                ToolEvent.tool.in_(KNOWLEDGE_TOOLS),
                ToolEvent.status != "refused",
                ToolEvent.created_at > datetime.now(UTC) - timedelta(seconds=60),
            )
        )
        or 0
    )


async def tool_calls_last_minute(db: AsyncSession, token: ModelToken, now: datetime) -> int:
    """Tool calls that ran in the last 60 s: per agent for agent tokens (across all of that
    agent's tokens), per token otherwise. Refusals don't count, so a refused caller isn't
    locked out for longer than the window."""
    stmt = (
        select(func.count())
        .select_from(ToolEvent)
        .where(
            ToolEvent.owner_id == token.owner_id,
            ToolEvent.status != "refused",
            # Knowledge searches and app_run have their own budgets.
            ToolEvent.tool.not_in((*KNOWLEDGE_TOOLS, "app_run")),
            ToolEvent.created_at > now - timedelta(seconds=60),
        )
    )
    if token.purpose in AGENT_PURPOSES and token.agent_id is not None:
        stmt = stmt.join(ModelToken, ModelToken.id == ToolEvent.token_id).where(
            ToolEvent.agent_id == token.agent_id, ModelToken.purpose.in_(AGENT_PURPOSES)
        )
    else:
        stmt = stmt.where(ToolEvent.token_id == token.id)
    return int(await db.scalar(stmt) or 0)
