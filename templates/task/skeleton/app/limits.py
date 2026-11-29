"""A task's limits: what it may spend before it must stop."""

from dataclasses import dataclass
from typing import Any

from . import messages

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
        """Raise ValueError (a plain sentence) when any limit is above its maximum."""
        if self.time_s > MAX_TIME_MINUTES * 60:
            raise ValueError(messages.LIMIT_TOO_HIGH.format(name="time", max=MAX_TIME_MINUTES))
        if self.tool_calls > MAX_TOOL_CALLS:
            raise ValueError(messages.LIMIT_TOO_HIGH.format(name="tool calls", max=MAX_TOOL_CALLS))
        if self.cost_usd > MAX_COST_USD:
            raise ValueError(messages.LIMIT_TOO_HIGH.format(name="cost", max=MAX_COST_USD))
