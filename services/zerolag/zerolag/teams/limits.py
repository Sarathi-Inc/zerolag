"""A team lead's jobs: $3 per task by default (`TEAM_LEAD_USD`), never above the owner's
`employee_run_usd_max`. A lead is an AI employee with anyone on its Can ask list."""

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.handoffs.models import CanAsk
from zerolag.teams import TEAM_LEAD_USD


async def is_lead(db: AsyncSession, project_id: str) -> bool:
    found = await db.scalar(
        select(CanAsk.employee_project_id).where(CanAsk.employee_project_id == project_id).limit(1)
    )
    return found is not None


def lead_usd(default: Decimal, settings: Any) -> Decimal:
    """A lead's per-task dollars: at least `TEAM_LEAD_USD`, at most `employee_run_usd_max`."""
    cap = Decimal(str(settings.employee_run_usd_max))
    return min(max(Decimal(str(default)), TEAM_LEAD_USD), cap)
