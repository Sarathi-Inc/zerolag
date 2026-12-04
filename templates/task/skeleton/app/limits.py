"""A task's limits: what it may spend before it must stop."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import messages

if TYPE_CHECKING:
    from .taskstore import Task, TaskStore, TaskUsage

EXPIRY = timedelta(hours=24)


class LimitTooHigh(ValueError):
    """A request asked for more than the agent allows."""


MAX_TIME_MINUTES = 240
MAX_TOOL_CALLS = 1000
MAX_COST_USD = 20.0


@dataclass(frozen=True)
class Limits:
    time_s: int = 1800
    tool_calls: int = 150
    cost_usd: float = 2.0
    item_time_s: int = 300

    @classmethod
    def from_spec(cls, d: dict[str, Any]) -> "Limits":
        """From `agent.yaml`'s `task.limits` (`time_minutes`, `tool_calls`, `cost_usd`);
        missing keys keep their defaults."""
        base = cls()
        return cls(
            time_s=int(d["time_minutes"] * 60) if "time_minutes" in d else base.time_s,
            tool_calls=int(d.get("tool_calls", base.tool_calls)),
            cost_usd=float(d.get("cost_usd", base.cost_usd)),
        )

    def check_ceiling(self) -> None:
        """Raise ValueError (a plain sentence) when any limit is not above zero or is above
        its maximum."""
        for name, value in (
            ("time_minutes", self.time_s),
            ("tool_calls", self.tool_calls),
            ("cost_usd", self.cost_usd),
            ("item_time_s", self.item_time_s),
        ):
            if value <= 0:
                raise ValueError(messages.limit_not_positive(name))
        if self.time_s > MAX_TIME_MINUTES * 60:
            raise ValueError(messages.limit_too_high("time_minutes", MAX_TIME_MINUTES))
        if self.tool_calls > MAX_TOOL_CALLS:
            raise ValueError(messages.limit_too_high("tool_calls", MAX_TOOL_CALLS))
        if self.cost_usd > MAX_COST_USD:
            raise ValueError(messages.limit_too_high("cost_usd", MAX_COST_USD))

    def lowered(self, request: dict[str, Any] | None) -> "Limits":
        """This agent's limits, lowered by a task request (`time_minutes`, `tool_calls`,
        `cost_usd`). A request can never raise them."""
        request = request or {}
        changes: dict[str, Any] = {}
        for key, field, mine, scale in (
            ("time_minutes", "time_s", self.time_s, 60),
            ("tool_calls", "tool_calls", self.tool_calls, 1),
            ("cost_usd", "cost_usd", self.cost_usd, 1),
        ):
            if key not in request:
                continue
            value = request[key]
            if value <= 0:
                raise ValueError(messages.limit_not_positive(key))
            if value * scale > mine:
                shown = mine // 60 if key == "time_minutes" else mine
                raise LimitTooHigh(messages.limit_too_high(key, shown))
            changes[field] = type(mine)(value * scale)
        return replace(self, **changes)


def stop_reason(usage: "TaskUsage", limits: Limits) -> str | None:
    """The sentence for the first limit reached (cost, then calls, then time), else None.
    Only running time counts: time spent queued never does."""
    if usage.cost_usd >= limits.cost_usd:
        return messages.STOPPED_COST.format(usd=limits.cost_usd)
    if usage.tool_calls >= limits.tool_calls:
        return messages.STOPPED_CALLS.format(n=limits.tool_calls)
    if usage.running_s >= limits.time_s:
        return messages.STOPPED_TIME.format(minutes=limits.time_s // 60)
    return None


def expired(created_at: datetime, now: datetime) -> bool:
    """True once a task is 24 hours old. A naive time is taken as UTC."""
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now - created_at >= EXPIRY


async def aged_out(store: "TaskStore", task: "Task", now: datetime) -> bool:
    """`expired`, with the time the task spent waiting for approvals left out (like the
    task's time limit): it can wait for as long as the approval lasts."""
    if not expired(task.created_at, now):
        return False
    waited = await store.waited_s(task.id, now)
    return expired(task.created_at + timedelta(seconds=waited), now)
