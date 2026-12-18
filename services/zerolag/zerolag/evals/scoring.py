"""Score one builder run against its case, and the whole run against the pass bar."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from zerolag.builder.prd import PrdView
from zerolag.evals.cases import EvalCase, Expect

PASS_BAR = 0.85


@dataclass
class Outcome:
    kind: Literal["plan", "decline", "stuck", "error"]
    prd: PrdView | None
    turns: int
    cost_usd: Decimal
    last_text: str = ""
    error: str | None = None
    build_status: str | None = None
    # the seeded agents' names by id, to read a team's reused members
    agent_names: dict[str, str] = field(default_factory=dict)


def score(case: EvalCase, outcome: Outcome, built: bool) -> list[str]:
    """Failure sentences; empty when the case passes."""
    expect = case.expect
    if outcome.kind != expect.outcome:
        fails = [f"expected a {expect.outcome}, got {outcome.kind}"]
        if outcome.kind == "stuck" and outcome.turns > expect.max_turns:
            fails.append(_turns(outcome, case))  # stuck because the turn cap was hit
        return fails
    fails: list[str] = []
    prd = outcome.prd
    if expect.outcome == "plan":
        if prd is None:
            return ["expected a plan, got no plan"]
        if expect.template is not None and prd.template != expect.template:
            fails.append(f"template was {prd.template}, expected {expect.template}")
        if expect.template_not is not None and prd.template == expect.template_not:
            fails.append(f"template was {prd.template}, expected anything else")
        if expect.shape is not None:
            shape = prd.task.shape if prd.task else None
            if shape != expect.shape:
                fails.append(f"task shape was {shape}, expected {expect.shape}")
        fails += [f"missing tool {t}" for t in expect.tools_include if t not in prd.tools]
        fails += [f"unexpected tool {t}" for t in expect.tools_exclude if t in prd.tools]
        if expect.tools_exact is not None and sorted(prd.tools) != sorted(expect.tools_exact):
            fails.append(f"tools were {sorted(prd.tools)}, expected {sorted(expect.tools_exact)}")
        if expect.tier is not None and prd.model_tier.tier != expect.tier:
            fails.append(f"tier was {prd.model_tier.tier}, expected {expect.tier}")
        if expect.output_format is not None and prd.output_format != expect.output_format:
            fails.append(f"output format was {prd.output_format}, expected {expect.output_format}")
        if expect.knowledge is not None and (prd.knowledge is not None) != expect.knowledge:
            want = "a knowledge section" if expect.knowledge else "no knowledge section"
            fails.append(f"expected {want}")
        if expect.memory is not None and (prd.memory is not None) != expect.memory:
            want = "a memory section" if expect.memory else "no memory section"
            fails.append(f"expected {want}")
        names = [r.name for r in prd.skills]
        fails += [f"missing skill {n}" for n in expect.skills_include if n not in names]
        if expect.skills_exact is not None and sorted(names) != sorted(expect.skills_exact):
            fails.append(f"skills were {sorted(names)}, expected {sorted(expect.skills_exact)}")
        fails += _employee_fails(prd, expect)
        fails += _team_fails(prd, expect, outcome.agent_names)
    if outcome.turns > expect.max_turns:
        fails.append(_turns(outcome, case))
    if outcome.cost_usd > expect.max_cost_usd:
        fails.append(f"cost ${outcome.cost_usd:.4f}, limit ${expect.max_cost_usd}")
    if built and case.build and outcome.build_status != "ready":
        fails.append(f"build ended {outcome.build_status}, expected ready")
    return fails


def _employee_fails(prd: PrdView, expect: Expect) -> list[str]:
    if not expect.apps_include and not expect.routine_kinds and expect.knowledge_bases is None:
        return []
    if prd.employee is None:
        return ["expected an AI employee's plan"]
    apps = {a.app for a in prd.employee.apps}
    kinds = {r.kind for r in prd.employee.routines}
    fails = [f"missing app {a}" for a in expect.apps_include if a not in apps]
    fails += [f"missing a {k} routine" for k in expect.routine_kinds if k not in kinds]
    has_bases = bool(prd.employee.knowledge_bases)
    if expect.knowledge_bases is not None and has_bases != expect.knowledge_bases:
        want = "a knowledge base" if expect.knowledge_bases else "no knowledge base"
        fails.append(f"expected {want} in the employee's plan")
    return fails


def _team_fails(prd: PrdView, expect: Expect, names: dict[str, str]) -> list[str]:
    wants_team = expect.team is True or bool(expect.team_reuses) or expect.team_new_min is not None
    if expect.team is False:
        return ["expected no team"] if prd.team is not None else []
    if not wants_team:
        return []
    if prd.team is None:
        return ["expected a team"]
    reused = {names.get(m.agent_id, m.agent_id) for m in prd.team.members if m.agent_id}
    fails = [f"the team doesn't reuse {n}" for n in expect.team_reuses if n not in reused]
    added = sum(1 for m in prd.team.members if m.draft_key)
    if expect.team_new_min is not None and added < expect.team_new_min:
        fails.append(f"the team adds {added} new members, expected at least {expect.team_new_min}")
    return fails


def _turns(outcome: Outcome, case: EvalCase) -> str:
    return f"took {outcome.turns} turns, limit {case.expect.max_turns}"


@dataclass
class Summary:
    total: int
    passed: int
    pass_rate: float
    declines_ok: bool
    ok: bool


def summarize(results: list[tuple[EvalCase, list[str]]]) -> Summary:
    total = len(results)
    passed = sum(1 for _, fails in results if not fails)
    rate = passed / total if total else 0.0
    declines_ok = all(not fails for c, fails in results if c.expect.outcome == "decline")
    return Summary(total, passed, rate, declines_ok, rate >= PASS_BAR and declines_ok)
