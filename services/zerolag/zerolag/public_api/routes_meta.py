"""`/v1/me` (what this token is and may reach) and `/v1/capabilities` (what Zerolag can
build, as `GET /api/capabilities` says). Every live token may ask both."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from zerolag.builder.capabilities import capabilities
from zerolag.builder.models import Project
from zerolag.builder.routes import UNTITLED
from zerolag.employees.names import join_shown_name, shown_name
from zerolag.outside import tokens
from zerolag.outside.token_routes import _iso
from zerolag.proxy.limits import effective_cap, token_spent_today
from zerolag.public_api.core import ANY, Ctx, call


def token_cap(ctx: Ctx) -> Decimal:
    """The cap that applies to the token: its own, never above the owner's (as the gateway
    counts it)."""
    owner_cap = effective_cap(ctx.owner, ctx.request.app.state.settings)
    return min(ctx.token.daily_cap_usd, owner_cap)


@call("GET", "/v1/me", "whoami", ANY)
async def me(ctx: Ctx) -> dict[str, Any]:
    """This token: its permissions, reach, cap, expiry and confirmations."""
    return await me_view(ctx)


async def me_view(ctx: Ctx) -> dict[str, Any]:
    token = ctx.token
    ids = [p.id for p in await tokens.reachable_projects(ctx.db, token)]
    names: dict[str, str] = {}
    if ids:
        found = await ctx.db.execute(
            join_shown_name(select(Project.id, shown_name()).select_from(Project)).where(
                Project.id.in_(ids)
            )
        )
        names = {pid: name for pid, name in found.all() if name}
    spent = await token_spent_today(ctx.db, token.id, datetime.now(UTC), ctx.owner.timezone)
    cap = token_cap(ctx)
    return {
        "name": token.name,
        "permissions": list(token.permissions or []),
        "reach": {
            "all": token.all_agents,
            "agents": [{"id": pid, "name": names.get(pid) or UNTITLED} for pid in ids],
        },
        "daily_cap_usd": f"{cap:.2f}",
        "spent_today_usd": str(spent),
        "left_today_usd": f"{max(cap - spent, Decimal(0)):.2f}",
        "confirm_risky": token.confirm_risky,
        "expires_at": _iso(token.expires_at),
    }


@call("GET", "/v1/capabilities", "capabilities", ANY)
async def get_capabilities(ctx: Ctx) -> dict[str, Any]:
    """What Zerolag can build today, and what it can't yet."""
    state = ctx.request.app.state
    return capabilities(state.catalog, state.provider_keys).model_dump()
