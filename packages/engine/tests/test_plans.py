"""A plan only tightens a spec's limits (ADR 0012 §6, #140)."""

from pathlib import Path

import pytest

from agent_engine.plans import PLAN_LIMITS, PlanNotValid, tighten
from agent_spec import load_spec

SPEC = load_spec(Path(__file__).resolve().parents[3] / "examples" / "support-triage.yaml")


def test_a_plan_lowers_limits_and_never_raises_them():
    tight = tighten(SPEC, {"max_duration_seconds": 30, "max_cost_credits": 100})
    assert tight.limits.max_duration_seconds == 30  # the spec's 120, lowered
    assert tight.limits.max_cost_credits == SPEC.limits.max_cost_credits  # 100 is looser
    assert tight.limits.max_model_tokens == SPEC.limits.max_model_tokens  # not in the plan
    assert SPEC.limits.max_duration_seconds == 120  # the published spec is untouched


def test_no_plan_or_a_looser_one_changes_nothing():
    assert tighten(SPEC, None) is SPEC
    assert tighten(SPEC, {"max_connector_calls": 1000}) is SPEC


@pytest.mark.parametrize(
    "plan",
    [
        {"max_nesting_depth": 1},
        {"max_cost_credits": 0},
        {"max_cost_credits": -1},
        {"max_duration_seconds": True},
        {"max_duration_seconds": "60"},
    ],
)
def test_a_plan_limits_only_runtime_limits_with_positive_numbers(plan):
    with pytest.raises(PlanNotValid):
        tighten(SPEC, plan)


def test_platform_db_knows_the_same_plan_limits():
    from platform_db.callers import PLAN_LIMITS as STORED

    assert STORED == PLAN_LIMITS
