from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken

_QUANTUM = Decimal("0.000001")


def effective_cap(user: User, settings: Settings) -> Decimal:
    if user.daily_cap_usd is not None:
        return user.daily_cap_usd
    return settings.default_daily_cap_usd


async def spent_today(db: AsyncSession, owner_id: str, now: datetime) -> Decimal:
    now = now.astimezone(UTC)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    total = await db.scalar(
        select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)).where(
            UsageEvent.owner_id == owner_id,
            UsageEvent.created_at >= start,
            UsageEvent.created_at < start + timedelta(days=1),
        )
    )
    return Decimal(total).quantize(_QUANTUM)


async def requests_last_minute(db: AsyncSession, agent_id: str, now: datetime) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(UsageEvent)
        .join(ModelToken, ModelToken.id == UsageEvent.token_id)
        .where(
            UsageEvent.agent_id == agent_id,
            ModelToken.purpose == "agent",  # test sessions share the id but not the limit
            UsageEvent.created_at > now - timedelta(seconds=60),
        )
    )
    return int(count or 0)
