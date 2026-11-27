from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.proxy.limits import effective_cap, spent_today

router = APIRouter(prefix="/api/usage")


@router.get("/today")
async def usage_today(
    request: Request, db: Db, user: Annotated[User, Depends(current_user)]
) -> dict[str, str]:
    now = datetime.now(UTC)
    spent = await spent_today(db, user.id, now)
    cap = effective_cap(user, request.app.state.settings)
    remaining = max(cap - spent, Decimal(0))
    resets = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return {
        "spent_usd": f"{spent:.6f}",
        "cap_usd": f"{cap:.2f}",
        "remaining_usd": f"{remaining:.6f}",
        "resets_at": resets.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
