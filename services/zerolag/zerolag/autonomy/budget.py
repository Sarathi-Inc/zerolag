"""The budget for automatic work (Level 8): improvements, weekly re-runs, shadows and clean-up
proposals the agent starts by itself.

All of it stops for the day once the owner has spent `BUDGET_SHARE` of their daily cap
(model and tool spend, as the gateway counts it), and an agent starts at most `MAX_PER_DAY`
automatic improvements per UTC day. Work already running finishes; the owner's own actions
never read this."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.autonomy.models import AgentAutonomy
from zerolag.proxy.limits import effective_cap, spent_today

BUDGET_SHARE = Decimal("0.25")
MAX_PER_DAY = 1


async def can_spend(app: Any, owner_id: str, now: datetime) -> bool:
    """Whether automatic work may start now: the owner has spent less than `BUDGET_SHARE` of
    their effective daily cap today (their day, as the gateway counts it)."""
    async with app.state.sessionmaker() as db:
        user = await db.get(User, owner_id)
        if user is None:
            await db.commit()
            return False
        cap = effective_cap(user, app.state.settings)
        spent = await spent_today(db, owner_id, now, tz=user.timezone)
        await db.commit()
    return spent < cap * BUDGET_SHARE


async def take_slot(db: AsyncSession, row: AgentAutonomy, now: datetime) -> bool:
    """Count one automatic improvement for the agent today; False when it already started
    `MAX_PER_DAY` today (UTC). A new day starts the count again. The caller holds `row`
    locked (`store.ensure_row`) and commits."""
    today = now.astimezone(UTC).date()
    if row.auto_day != today:
        row.auto_day, row.auto_started = today, 0
    if row.auto_started >= MAX_PER_DAY:
        return False
    row.auto_started += 1
    await db.flush()
    return True
