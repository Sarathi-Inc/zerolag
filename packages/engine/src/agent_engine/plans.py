"""Plan limits: a tenant's plan can only tighten a spec's limits (ADR 0012 §6, #140).

Each runtime limit a run executes with is the lower of the spec's and the plan's. A
plan never loosens a spec: a limit the plan doesn't set, or sets higher, stays as the
spec has it. The spec as published (and, for a package, as signed) never changes: the
run gets a tightened copy.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# The limits a run is held to while it runs. The nesting and expression limits are
# checked when a spec is validated, so a plan doesn't change them.
PLAN_LIMITS = (
    "max_duration_seconds",
    "max_cost_credits",
    "max_model_tokens",
    "max_connector_calls",
    "max_parallel_nodes",
    "max_payload_bytes",
)


class PlanNotValid(ValueError):
    pass


def check_plan(plan: Mapping[str, Any]) -> dict[str, float | int]:
    """A plan's limits, checked: known names, positive numbers."""
    unknown = sorted(set(plan) - set(PLAN_LIMITS))
    if unknown:
        raise PlanNotValid(f"a plan can't limit {unknown}; it may limit {list(PLAN_LIMITS)}")
    checked: dict[str, float | int] = {}
    for name, value in plan.items():
        if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
            raise PlanNotValid(f"{name} must be a positive number, not {value!r}")
        checked[name] = value if name == "max_cost_credits" else int(value)
    return checked


def tighten(spec: Any, plan: Mapping[str, Any] | None) -> Any:
    """The spec a run executes under this plan: never looser than the spec itself."""
    if not plan:
        return spec
    caps = check_plan(plan)
    limits = spec.limits
    tighter = {
        name: min(getattr(limits, name), cap)
        for name, cap in caps.items()
        if cap < getattr(limits, name)
    }
    if not tighter:
        return spec
    return spec.model_copy(update={"limits": limits.model_copy(update=tighter)})
