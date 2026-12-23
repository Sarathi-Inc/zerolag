from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.proxy.limits import (
    agent_cap,
    agent_spent_today,
    day_bounds,
    effective_cap,
    limit_refusal,
    monthly_cap,
    spent_this_month,
    spent_today,
    with_contact,
)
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
) -> dict[str, str | None]:
    settings = request.app.state.settings
    now = datetime.now(UTC)
    tz = user.timezone
    spent = await spent_today(db, user.id, now, tz=tz)
    cap = effective_cap(user, settings)
    month_cap = monthly_cap(user, settings)
    refusal = await limit_refusal(db, user, settings, now)
    agent_spent = await agent_spent_today(db, user.id, now, tz=tz)
    remaining = max(cap - spent, Decimal(0))
    if refusal is not None and refusal.code in ("org_daily_limit", "org_monthly_limit"):
        remaining = Decimal(0)  # the organisation's total stops spending before the share does
    resets = day_bounds(now, tz)[1]
    return {
        "spent_usd": f"{spent:.6f}",
        "cap_usd": f"{cap:.2f}",
        "agent_spent_usd": f"{agent_spent:.6f}",
        "agent_cap_usd": f"{agent_cap(cap, settings):.2f}",
        "remaining_usd": f"{remaining:.6f}",
        "resets_at": resets.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "monthly_cap_usd": None if month_cap is None else f"{month_cap:.2f}",
        "month_spent_usd": f"{await spent_this_month(db, user.id, now, tz=tz):.6f}",
        # the sentence the Studio shows while spending is refused (with who to ask), or None
        "limit_message": (
            None if refusal is None else with_contact(refusal.sentence, refusal.code, settings)
        ),
    }
