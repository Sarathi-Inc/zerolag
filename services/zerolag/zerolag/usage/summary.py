"""Usage summary: spend per day, model, source, agent and tool over a window of days in the
user's time zone (UTC when none is set), the same days the daily cap counts.

Two grouped SQL queries (model calls: day x model x token purpose x project; tool calls:
day x tool x project) do the aggregation; the few resulting rows are folded into the
response shapes and the days are zero-filled here. Tool calls are their own source,
"tools", whichever token made them; refused tool calls cost nothing and aren't counted.

An event's project: a deployed or test agent's through its runtime; an AI employee's is its
`agent_id` itself (an employee has no runtime). The Assistant's own project stays under
"Other API use", as before.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.assistant.identity import KIND as ASSISTANT_KIND
from zerolag.builder.models import Project
from zerolag.models_catalog.catalog import Catalog
from zerolag.proxy.limits import (
    agent_cap,
    agent_spent_today,
    day_bounds,
    effective_cap,
    midnight,
    spent_today,
    zone,
)
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken
from zerolag.runtime.models import AgentRuntime
from zerolag.tools.models import ToolEvent

SOURCES = {
    "builder": "builder",
    "preview": "test",
    "agent": "deployed",
    "dev": "api",
    "knowledge": "knowledge",
    "browser": "tools",  # a browser job's own model calls (dev and test callers)
    "assistant": "assistant",  # the Assistant's jobs (and its browser jobs)
    "assistant_outside": "assistant",  # its outside tasks (a personal token's)
    "employee": "employees",  # AI employees' routine runs and chats
    "judge": "test",  # judging saved tests' answers and sorting feedback
    "improver": "builder",  # the improver's and autonomy's rewrites: building agents
}
# Memory upkeep, and any purpose this table doesn't know yet: counted, never a crash
OTHER_SOURCE = "other"
TOOLS = "tools"
BUILDING = "Building agents"
OTHER = "Other API use"


@dataclass
class _Sum:
    cost: Decimal = Decimal(0)
    calls: int = 0
    input: int = 0
    output: int = 0

    def add(self, cost: Decimal, calls: int, inp: int, out: int) -> None:
        self.cost += cost
        self.calls += calls
        self.input += inp
        self.output += out


def _project_join(agent_id: Any, owner_id: str) -> Any:
    """The Project join condition for an event whose agent id is `agent_id`."""
    return (
        (Project.id == func.coalesce(AgentRuntime.project_id, agent_id))
        & (Project.owner_id == owner_id)
        & (Project.kind != ASSISTANT_KIND)
    )


def _num(d: Decimal) -> float:
    return float(round(d, 6))


async def usage_summary(
    db: AsyncSession,
    user: User,
    catalog: Catalog,
    settings: Any,
    days: int,
    project_id: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    tz = user.timezone
    z = zone(tz)
    zone_name = getattr(z, "key", "UTC")  # the name Postgres reads; UTC when none or unknown
    today = now.astimezone(z).date()
    first = today - timedelta(days=days - 1)
    start = midnight(first, z)

    day = func.date_trunc("day", func.timezone(zone_name, UsageEvent.created_at)).label("day")
    stmt = (
        select(
            day,
            UsageEvent.model_id,
            ModelToken.purpose,
            Project.id.label("project_id"),
            Project.title,
            func.coalesce(func.sum(UsageEvent.cost_usd), 0).label("cost"),
            func.count().label("calls"),
            func.coalesce(func.sum(UsageEvent.input_tokens), 0).label("inp"),
            func.coalesce(func.sum(UsageEvent.output_tokens), 0).label("out"),
        )
        .join(ModelToken, ModelToken.id == UsageEvent.token_id)
        .outerjoin(
            AgentRuntime,
            (AgentRuntime.id == UsageEvent.agent_id) & (AgentRuntime.owner_id == user.id),
        )
        .outerjoin(Project, _project_join(UsageEvent.agent_id, user.id))
        .where(UsageEvent.owner_id == user.id, UsageEvent.created_at >= start)
        .group_by(day, UsageEvent.model_id, ModelToken.purpose, Project.id, Project.title)
    )
    if project_id is not None:
        stmt = stmt.where(Project.id == project_id)

    per_day: dict[date, _Sum] = defaultdict(_Sum)
    per_model: dict[str, _Sum] = defaultdict(_Sum)
    per_source: dict[str, _Sum] = defaultdict(_Sum)
    per_agent: dict[tuple[str | None, str], _Sum] = defaultdict(_Sum)
    total = _Sum()
    for r in (await db.execute(stmt)).all():
        cost = Decimal(r.cost)
        args = (cost, r.calls, int(r.inp), int(r.out))
        per_day[r.day.date()].add(*args)
        per_model[r.model_id].add(*args)
        per_source[SOURCES.get(r.purpose, OTHER_SOURCE)].add(*args)
        if r.project_id is not None:
            key = (r.project_id, r.title)
        elif r.purpose == "builder":
            key = (None, BUILDING)
        else:
            key = (None, OTHER)
        per_agent[key].add(*args)
        total.add(*args)

    tday = func.date_trunc("day", func.timezone(zone_name, ToolEvent.created_at)).label("day")
    tool_stmt = (
        select(
            tday,
            ToolEvent.tool,
            Project.id.label("project_id"),
            Project.title,
            func.coalesce(func.sum(ToolEvent.cost_usd), 0).label("cost"),
            func.count().label("calls"),
        )
        .outerjoin(
            AgentRuntime,
            (AgentRuntime.id == ToolEvent.agent_id) & (AgentRuntime.owner_id == user.id),
        )
        .outerjoin(Project, _project_join(ToolEvent.agent_id, user.id))
        .where(
            ToolEvent.owner_id == user.id,
            ToolEvent.created_at >= start,
            ToolEvent.status != "refused",
        )
        .group_by(tday, ToolEvent.tool, Project.id, Project.title)
    )
    if project_id is not None:
        tool_stmt = tool_stmt.where(Project.id == project_id)
    per_tool: dict[str, _Sum] = defaultdict(_Sum)
    for r in (await db.execute(tool_stmt)).all():
        args = (Decimal(r.cost), r.calls, 0, 0)
        per_day[r.day.date()].add(*args)
        per_tool[r.tool].add(*args)
        per_source[TOOLS].add(*args)
        key = (r.project_id, r.title) if r.project_id is not None else (None, OTHER)
        per_agent[key].add(*args)
        total.add(*args)

    def label(model_id: str) -> str:
        info = catalog.get(model_id)
        return info.label if info else model_id

    def ranked(items: dict[Any, _Sum]) -> list[tuple[Any, _Sum]]:
        return sorted(items.items(), key=lambda kv: (-kv[1].cost, str(kv[0])))

    spent = await spent_today(db, user.id, now, tz=tz)
    cap = effective_cap(user, settings)
    resets = day_bounds(now, tz)[1]
    today_info: dict[str, Any] = {
        "spentUsd": _num(spent),
        "capUsd": _num(cap),
        "agentSpentUsd": _num(await agent_spent_today(db, user.id, now, tz=tz)),
        "agentCapUsd": _num(agent_cap(cap, settings)),
        "resetsAt": resets.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if project_id is not None:  # this project's spend; the cap is the account's
        today_info["spentUsd"] = _num(per_day[today].cost if today in per_day else Decimal(0))
        today_info["accountSpentUsd"] = _num(spent)
    empty = _Sum()
    return {
        "today": today_info,
        "daily": [
            {
                "date": (d := first + timedelta(days=i)).isoformat(),
                "costUsd": _num(per_day.get(d, empty).cost),
                "calls": per_day.get(d, empty).calls,
            }
            for i in range(days)
        ],
        "byModel": [
            {
                "modelId": m,
                "label": label(m),
                "costUsd": _num(v.cost),
                "calls": v.calls,
                "inputTokens": v.input,
                "outputTokens": v.output,
            }
            for m, v in ranked(per_model)
        ],
        "bySource": [
            {"source": s, "costUsd": _num(v.cost), "calls": v.calls} for s, v in ranked(per_source)
        ],
        "byAgent": [
            {"projectId": pid, "name": name, "costUsd": _num(v.cost), "calls": v.calls}
            for (pid, name), v in ranked(per_agent)
        ],
        "byTool": [
            {"tool": t, "calls": v.calls, "costUsd": _num(v.cost)} for t, v in ranked(per_tool)
        ],
        "totals": {"costUsd": _num(total.cost), "calls": total.calls},
    }
