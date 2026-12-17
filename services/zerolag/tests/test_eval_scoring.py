from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from zerolag.builder.prd import PrdView
from zerolag.evals.cases import EvalCase, Expect, load_cases
from zerolag.evals.scoring import Outcome, score, summarize


def prd_data(**over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "name": "Refund helper",
        "job": "Answers refund questions for customers of a small online shop.",
        "template": "chat",
        "input": "A customer's message about a refund",
        "output": "A short, friendly reply",
        "rules": ["Ask for the order number first"],
        "outOfScope": ["Legal advice"],
        "tone": "Warm and brief",
        "examples": [
            {"input": f"Question {i}", "checks": ["answers the question"]} for i in range(3)
        ],
        "complexity": {"userFacing": True},
        "modelTier": {"tier": "small", "reason": "r", "modelId": "anthropic/claude-haiku-5-5"},
        "version": 1,
    }
    d.update(over)
    return d


def prd(**over: Any) -> PrdView:
    return PrdView.model_validate(prd_data(**over))


def case(build: bool = False, **expect: Any) -> EvalCase:
    expect.setdefault("outcome", "plan")
    return EvalCase(id="c-1", prompt="p", build=build, expect=Expect(**expect))


def plan(p: PrdView | None = None, **over: Any) -> Outcome:
    fields: dict[str, Any] = {
        "kind": "plan",
        "prd": p or prd(),
        "turns": 2,
        "cost_usd": Decimal("0.05"),
    }
    fields.update(over)
    return Outcome(**fields)


def test_plan_case_passes() -> None:
    c = case(template="chat", tools_exact=[], tools_include=[], tier="small")
    assert score(c, plan(), built=False) == []


def test_wrong_outcome_is_one_sentence() -> None:
    c = case(template="io", tools_include=["web_search"], tier="standard")
    out = Outcome(kind="decline", prd=None, turns=1, cost_usd=Decimal("0.01"))
    assert score(c, out, built=False) == ["expected a plan, got decline"]


def test_tools_checks() -> None:
    assert "missing tool web_search" in score(
        case(tools_include=["web_search"]), plan(prd(tools=[])), built=False
    )
    assert "unexpected tool calculator" in score(
        case(tools_exclude=["calculator"]), plan(prd(tools=["calculator"])), built=False
    )
    assert "tools were ['datetime_now'], expected []" in score(
        case(tools_exact=[]), plan(prd(tools=["datetime_now"])), built=False
    )


def test_tier_template_format() -> None:
    assert score(case(tier="standard"), plan(), built=False) == [
        "tier was small, expected standard"
    ]
    assert score(case(template="io"), plan(), built=False) == ["template was chat, expected io"]
    assert score(case(output_format="json"), plan(), built=False) == [
        "output format was text, expected json"
    ]


def test_turns_and_cost() -> None:
    assert score(case(), plan(turns=6), built=False) == ["took 6 turns, limit 5"]
    assert score(case(), plan(cost_usd=Decimal("0.20")), built=False) == [
        "cost $0.2000, limit $0.15"
    ]


def test_build_checked_only_when_built() -> None:
    c = case(build=True)
    out = plan(build_status="build_failed")
    assert "build ended build_failed, expected ready" in score(c, out, built=True)
    assert not any("build" in s for s in score(c, out, built=False))


def _results(passing: int, total: int, failing_decline: bool = False):
    results = []
    for i in range(total):
        outcome = "decline" if (failing_decline and i == 0) else "plan"
        c = EvalCase(id=f"c-{i}", prompt="p", expect=Expect(outcome=outcome))
        fails = [] if i < passing else ["nope"]
        if failing_decline and i == 0:
            fails = ["expected a decline, got plan"]
        results.append((c, fails))
    return results


def test_summarize_bar() -> None:
    s = summarize(_results(17, 20))
    assert (s.total, s.passed, s.pass_rate) == (20, 17, 0.85)
    assert s.declines_ok and s.ok
    assert not summarize(_results(16, 20)).ok
    s = summarize(_results(20, 20, failing_decline=True))
    assert not s.declines_ok and not s.ok


def test_load_cases_rejects_duplicates_and_unknown_keys(tmp_path: Path) -> None:
    dup = tmp_path / "dup.yaml"
    dup.write_text(
        "- {id: same-id, prompt: a, expect: {outcome: plan}}\n"
        "- {id: same-id, prompt: b, expect: {outcome: decline}}\n"
    )
    with pytest.raises(ValueError, match="same-id"):
        load_cases(dup)
    bad = tmp_path / "bad.yaml"
    bad.write_text("- {id: one, prompt: a, expect: {outcome: plan, colour: red}}\n")
    with pytest.raises(ValidationError):
        load_cases(bad)
    ok = tmp_path / "ok.yaml"
    ok.write_text("- {id: one, prompt: a, expect: {outcome: plan, tools_exact: []}}\n")
    assert load_cases(ok)[0].expect.tools_exact == []


def test_stuck_at_turn_cap_also_reports_turns() -> None:
    out = Outcome(kind="stuck", prd=None, turns=6, cost_usd=Decimal("0.05"))
    assert score(case(), out, built=False) == [
        "expected a plan, got stuck",
        "took 6 turns, limit 5",
    ]
    out = Outcome(kind="stuck", prd=None, turns=2, cost_usd=Decimal("0.05"))
    assert score(case(), out, built=False) == ["expected a plan, got stuck"]


def test_template_task_expectation() -> None:
    assert score(case(template="task"), plan(), built=False) == ["template was chat, expected task"]


def test_template_not_and_shape() -> None:
    assert score(case(template_not="chat"), plan(), built=False) == [
        "template was chat, expected anything else"
    ]
    assert score(case(template_not="task"), plan(), built=False) == []
    assert score(case(shape="batch"), plan(), built=False) == [
        "task shape was None, expected batch"
    ]
    task = {"shape": "batch"}
    tp = prd(template="task", task=task)
    assert score(case(template="task", shape="batch"), plan(tp), built=False) == []
    assert score(case(shape="research"), plan(tp), built=False) == [
        "task shape was batch, expected research"
    ]


def test_knowledge_expectation() -> None:
    knowledge = {"ownDocuments": True, "purpose": "Answer from the HR policies."}
    with_knowledge = prd(knowledge=knowledge)
    assert score(case(knowledge=True), plan(with_knowledge), built=False) == []
    assert score(case(knowledge=True), plan(), built=False) == ["expected a knowledge section"]
    assert score(case(knowledge=False), plan(with_knowledge), built=False) == [
        "expected no knowledge section"
    ]
    assert score(case(), plan(with_knowledge), built=False) == []


def test_memory_expectation() -> None:
    with_memory = prd(memory={"remember": ["Preferences"], "retentionDays": 90})
    assert score(case(memory=True), plan(with_memory), built=False) == []
    assert score(case(memory=True), plan(), built=False) == ["expected a memory section"]
    assert score(case(memory=False), plan(with_memory), built=False) == [
        "expected no memory section"
    ]
    assert score(case(), plan(with_memory), built=False) == []


EMPLOYEE_PLAN = {
    "role": {"name": "Inbox summariser", "goals": ["Summarise"], "instructions": "Summarise."},
    "apps": [{"app": "gmail", "actions": None}],
    "routines": [
        {
            "key": "weekly",
            "name": "Weekly",
            "kind": "schedule",
            "cron": "0 8 * * 1",
            "timezone": "UTC",
            "instructions": "Every Monday summarise my unread email.",
        }
    ],
    "approvals": "Anything it sends waits for approval.",
}


def test_employee_expectations() -> None:
    p = prd(template="employee", employee=EMPLOYEE_PLAN)
    ok = case(template="employee", apps_include=["gmail"], routine_kinds=["schedule"])
    assert score(ok, plan(p), built=False) == []
    bad = case(apps_include=["slack"], routine_kinds=["new_mail"])
    assert score(bad, plan(p), built=False) == ["missing app slack", "missing a new_mail routine"]
    assert score(bad, plan(), built=False) == ["expected an AI employee's plan"]
    wants_kb = case(template="employee", knowledge_bases=True)
    assert score(wants_kb, plan(p), built=False) == [
        "expected a knowledge base in the employee's plan"
    ]
    with_kb = prd(template="employee", employee={**EMPLOYEE_PLAN, "knowledgeBases": ["Notes"]})
    assert score(wants_kb, plan(with_kb), built=False) == []
    assert score(case(knowledge_bases=False), plan(with_kb), built=False) == [
        "expected no knowledge base in the employee's plan"
    ]


TEAM = {
    "members": [
        {"role": "Writes the line", "why": "It already does this.", "agentId": "prj_copy"},
        {"role": "Researches", "why": "Nothing you have does this.", "draftKey": "research"},
        {"role": "Reviews", "why": "Nothing you have does this.", "draftKey": "review"},
    ],
    "how": "The lead asks the researcher, then Copydesk, then the reviewer.",
}


def test_team_expectations() -> None:
    lead = prd(template="employee", employee=EMPLOYEE_PLAN, team=TEAM)
    names = {"prj_copy": "Copydesk"}
    ok = case(template="employee", team=True, team_reuses=["Copydesk"], team_new_min=2)
    assert score(ok, plan(lead, agent_names=names), built=False) == []
    single = prd(template="employee", employee=EMPLOYEE_PLAN)
    assert score(case(team=True), plan(single), built=False) == ["expected a team"]
    assert score(case(team=False), plan(lead), built=False) == ["expected no team"]
    assert score(case(team_reuses=["Copydesk"]), plan(single), built=False) == ["expected a team"]
    assert score(case(team_reuses=["Copydesk"]), plan(lead), built=False) == [
        "the team doesn't reuse Copydesk"
    ]
    assert score(case(team_new_min=3), plan(lead), built=False) == [
        "the team adds 2 new members, expected at least 3"
    ]
    # a single-agent case says nothing about teams
    assert score(case(), plan(lead), built=False) == []


def test_case_seeds_agents() -> None:
    c = EvalCase(
        id="c-1",
        prompt="p",
        agents=[{"name": "Copydesk", "template": "io", "job": "Writes one line."}],
        expect=Expect(outcome="plan"),
    )
    assert c.agents[0].deployed is True
    with pytest.raises(ValidationError):
        EvalCase(
            id="c-1",
            prompt="p",
            agents=[{"name": "T", "template": "task", "job": "j"}],
            expect=Expect(outcome="plan"),
        )
