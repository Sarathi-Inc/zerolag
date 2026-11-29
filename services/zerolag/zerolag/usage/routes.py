from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.proxy.limits import agent_cap, agent_spent_today, effective_cap, spent_today
from zerolag.usage.summary import usage_summary

router = APIRouter(prefix="/api/usage")


Days = Annotated[int, Query(ge=1, le=90)]


@router.get("")
async def usage(
    request: Request, db: Db, user: Annotated[User, Depends(current_user)], days: Days = 30
) -> dict[str, Any]:
    return await usage_summary(
        db, user, request.app.state.catalog, request.app.state.settings, days
    )


@router.get("/today")
async def usage_today(
    request: Request, db: Db, user: Annotated[User, Depends(current_user)]
) -> dict[str, str]:
    now = datetime.now(UTC)
    spent = await spent_today(db, user.id, now)
    cap = effective_cap(user, request.app.state.settings)
    agent_spent = await agent_spent_today(db, user.id, now)
    remaining = max(cap - spent, Decimal(0))
    resets = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return {
        "spent_usd": f"{spent:.6f}",
        "cap_usd": f"{cap:.2f}",
        "agent_spent_usd": f"{agent_spent:.6f}",
        "agent_cap_usd": f"{agent_cap(cap, request.app.state.settings):.2f}",
        "remaining_usd": f"{remaining:.6f}",
        "resets_at": resets.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
