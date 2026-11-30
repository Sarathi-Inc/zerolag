"""Test cases for `task` (long-running) agents: parsing, rules and evaluation."""

import copy
from typing import Any

import pytest
from test_generate_static import PRD, PROMPT

from zerolag.builder.prd import PrdView, TaskPlan
from zerolag.generate import checks, templates
from zerolag.generate.cases import (
    NO_KILL_CASE,
    Case,
    TaskCase,
    evaluate_task,
    parse_cases,
)

RESEARCH = TaskPlan.model_validate({"shape": "research"})
BATCH = TaskPlan.model_validate({"shape": "batch", "summary": True})

RESEARCH_CASES = """\
- example: 0
  task: {input: "Compare three open-source vector databases"}
  limits: {time_minutes: 5, tool_calls: 20, cost_usd: 0.30}
  expect: succeeded
  kill_after_events: 3
  checks: [{kind: contains, value: Qdrant}, {kind: used_tool, tool: web_search}]
- example: 1
  task: {input: "Summarise the history of SQLite"}
  expect: cancelled
  cancel_after_events: 2
  checks: []
- example: 2
  task: {input: "What is Postgres?"}
  expect: succeeded
  checks: [{kind: max_words, value: 900}]
"""

BATCH_CASES = """\
- example: 0
  task: {items: ["acme.com", "globex.com"], instruction: "Find each company's industry"}
  expect: succeeded
  kill_after_events: 4
  checks: [{kind: json_path_equals, path: succeeded, value: 2}]
- example: 1
  task: {items: [{name: Initech}, {name: Umbrella}, {name: Hooli}]}
  expect: succeeded
  checks: [{kind: json_schema_valid, schema: {type: object, required: [items, summary]}}]
"""


def _one(extra: str, shape: TaskPlan = RESEARCH) -> str:
    return (
        "- example: 0\n"
        '  task: {input: "q"}\n'
        "  expect: succeeded\n"
        "  kill_after_events: 2\n"
        "  checks: [{kind: contains, value: x}]\n" + extra
    )


def _parse(text: str, task: TaskPlan = RESEARCH, tools: tuple[str, ...] = ("web_search",)):
    return parse_cases(text, tools, template="task", task=task)


def test_parses_research_cases() -> None:
    cases = _parse(RESEARCH_CASES)
    assert all(isinstance(c, TaskCase) for c in cases)
    first = cases[0]
    assert first.task.input == "Compare three open-source vector databases"
    assert first.limits is not None and first.limits.tool_calls == 20
    assert first.expect == "succeeded" and first.kill_after_events == 3
    assert cases[1].cancel_after_events == 2 and cases[1].checks == []
    assert cases[2].limits is None and cases[2].kill_after_events is None


def test_parses_batch_cases() -> None:
    cases = _parse(BATCH_CASES, task=BATCH)
    assert cases[0].task.items == ["acme.com", "globex.com"]
    assert cases[0].task.instruction == "Find each company's industry"
    assert cases[1].task.instruction is None


def test_chat_cases_still_parse_as_before() -> None:
    from test_generate_static import CASES

    assert all(type(c) is Case for c in parse_cases(CASES))
    assert all(type(c) is Case for c in parse_cases(CASES, template="io"))


def test_needs_a_kill_case() -> None:
    text = RESEARCH_CASES.replace("  kill_after_events: 3\n", "")
    with pytest.raises(ValueError) as e:
        _parse(text)
    assert str(e.value) == NO_KILL_CASE
    assert NO_KILL_CASE == (
        "A long-running agent's tests need one case that restarts it (kill_after_events)."
    )


def test_at_most_five_cases() -> None:
    more = "".join(
        f'- example: {i}\n  task: {{input: "q{i}"}}\n  expect: succeeded\n'
        "  checks: [{kind: contains, value: x}]\n"
        for i in range(1, 6)
    )
    with pytest.raises(ValueError, match="^A long-running agent has at most 5 test cases.$"):
        _parse(_one(more))


@pytest.mark.parametrize(
    ("limits", "sentence"),
    [
        ("{time_minutes: 11}", "Test case 1 allows 11 minutes; a test case can run at most 10."),
        (
            "{tool_calls: 41}",
            "Test case 1 allows 41 tool calls; a test case can use at most 40.",
        ),
        (
            "{cost_usd: 0.75}",
            "Test case 1 allows $0.75; a test case can spend at most $0.50.",
        ),
    ],
)
def test_refuses_limits_over_the_case_caps(limits: str, sentence: str) -> None:
    with pytest.raises(ValueError) as e:
        _parse(_one(f"  limits: {limits}\n"))
    assert str(e.value) == sentence


def test_limits_may_only_lower_the_plans() -> None:
    low = TaskPlan.model_validate({"shape": "research", "limits": {"toolCalls": 10}})
    with pytest.raises(ValueError) as e:
        _parse(_one("  limits: {tool_calls: 20}\n"), task=low)
    assert str(e.value) == "Test case 1 allows more tool calls than the plan (10)."
    assert _parse(_one("  limits: {tool_calls: 10}\n"), task=low)[0].limits.tool_calls == 10


def test_kill_and_cancel_are_exclusive() -> None:
    with pytest.raises(ValueError) as e:
        _parse(_one("  cancel_after_events: 1\n"))
    assert str(e.value) == "Test case 1 can restart the agent or cancel the task, not both."


def test_cancel_case_must_expect_cancelled() -> None:
    text = _one(
        '- example: 1\n  task: {input: "q"}\n  expect: succeeded\n  cancel_after_events: 1\n'
        "  checks: []\n"
    )
    with pytest.raises(ValueError) as e:
        _parse(text)
    assert str(e.value) == "Test case 2 cancels the task, so it must expect cancelled."
    text = _one('- example: 1\n  task: {input: "q"}\n  expect: cancelled\n  checks: []\n')
    with pytest.raises(ValueError) as e:
        _parse(text)
    assert str(e.value) == "Test case 2 expects cancelled but never cancels the task."


@pytest.mark.parametrize("items", ["[a]", "[a, b, c, d, e, f]"])
def test_batch_items_two_to_five(items: str) -> None:
    text = BATCH_CASES.replace('["acme.com", "globex.com"]', items)
    with pytest.raises(ValueError) as e:
        _parse(text, task=BATCH)
    assert str(e.value) == "Test case 1 needs 2 to 5 items."


def test_task_must_match_the_plans_shape() -> None:
    with pytest.raises(ValueError) as e:
        _parse(BATCH_CASES, task=RESEARCH)
    assert str(e.value) == "Test case 1 sends a list of items, but this agent does research."
    with pytest.raises(ValueError) as e:
        _parse(RESEARCH_CASES, task=BATCH)
    assert str(e.value) == "Test case 1 sends a question, but this agent works on lists of items."


def test_unknown_keys_and_bad_expect_are_refused() -> None:
    with pytest.raises(ValueError, match="Test case 1 is invalid at 'expect'"):
        _parse(_one("").replace("expect: succeeded", "expect: failed"))
    with pytest.raises(ValueError, match="Test case 1 is invalid at 'input'"):
        _parse(_one("  input: q\n"))


def test_tool_checks_still_need_tools() -> None:
    with pytest.raises(ValueError, match="checks tool use, but this agent has no tools"):
        _parse(RESEARCH_CASES, tools=())


# ---- evaluate_task


def _task(status: str = "succeeded", result: Any = "Qdrant and Milvus lead.") -> dict[str, Any]:
    return {"id": "task_1", "status": status, "error": None, "result": result, "usage": {}}


TRACE = [{"name": "web_search", "ok": True, "called": True, "error": None, "result_urls": []}]


def test_evaluate_task_passes() -> None:
    case = _parse(RESEARCH_CASES)[0]
    assert evaluate_task(case, _task(), TRACE) == []


def test_evaluate_task_status_mismatch() -> None:
    case = _parse(RESEARCH_CASES)[0]
    assert evaluate_task(case, _task("stopped", None), TRACE) == [
        "The task ended stopped, expected succeeded."
    ]


def test_evaluate_task_expected_cancel() -> None:
    case = _parse(RESEARCH_CASES)[1]
    assert evaluate_task(case, _task("cancelled", None), []) == []


def test_evaluate_task_content_and_tool_checks() -> None:
    case = _parse(RESEARCH_CASES)[0]
    assert evaluate_task(case, _task(result="Milvus only."), []) == [
        "The reply doesn't mention 'Qdrant'",
        "The agent didn't use web_search.",
    ]


def test_evaluate_task_json_research_result() -> None:
    case = _parse(RESEARCH_CASES)[0]
    assert evaluate_task(case, _task(result={"top": "Qdrant"}), TRACE) == []


def test_evaluate_task_batch_result_is_checked_as_json() -> None:
    cases = _parse(BATCH_CASES, task=BATCH)
    result = {"items": [{}, {}], "succeeded": 2, "failed": [], "skipped": 0, "summary": "ok"}
    assert evaluate_task(cases[0], _task(result=result), []) == []
    assert evaluate_task(cases[1], _task(result=result), []) == []
    worse = dict(result, succeeded=1, failed=[{"index": 1, "error": "x"}])
    del worse["summary"]
    assert evaluate_task(cases[0], _task(result=worse), []) == [
        "'succeeded' in the reply is 1; expected 2"
    ]
    assert len(evaluate_task(cases[1], _task(result=worse), [])) == 1


def test_evaluate_task_missing_result() -> None:
    case = _parse(RESEARCH_CASES)[0]
    assert evaluate_task(case, _task(result=None), TRACE) == ["The task has no result to check."]


# ---- the static check


def _task_prd(shape: TaskPlan = RESEARCH) -> PrdView:
    data = {
        **copy.deepcopy(PRD),
        "template": "task",
        "tools": ["web_search"],
        "task": shape.model_dump(by_alias=True),
    }
    return PrdView.model_validate(data)


def test_static_check_runs_task_rules_for_task_packages() -> None:
    p = _task_prd()
    files = templates.render(p, {"prompt.md": PROMPT, "tests/cases.yaml": RESEARCH_CASES})
    assert all(r.passed for r in checks.static(p, files)), checks.static(p, files)
    no_kill = RESEARCH_CASES.replace("  kill_after_events: 3\n", "")
    files = templates.render(p, {"prompt.md": PROMPT, "tests/cases.yaml": no_kill})
    by_name = {r.name: r for r in checks.static(p, files)}
    case_check = by_name["The test cases cover every example"]
    assert not case_check.passed and case_check.detail == NO_KILL_CASE


def test_static_check_refuses_chat_cases_in_a_task_package() -> None:
    from test_generate_static import CASES

    p = _task_prd()
    files = templates.render(p, {"prompt.md": PROMPT, "tests/cases.yaml": CASES})
    detail = {r.name: r for r in checks.static(p, files)}["The test cases cover every example"]
    assert not detail.passed and "Test case 1 is invalid" in detail.detail


def test_static_check_for_chat_ignores_task_rules() -> None:
    from test_generate_static import CASES, prd

    p = prd()
    files = templates.render(p, {"prompt.md": PROMPT, "tests/cases.yaml": CASES})
    assert all(r.passed for r in checks.static(p, files))


# ---- the builder's instructions


def test_generation_prompt_explains_task_cases() -> None:
    from zerolag.builder.prompt import generation_prompt

    research = generation_prompt(_task_prd().model_dump(by_alias=True, mode="json"), "fits")
    for text in (
        "kill_after_events",
        "cancel_after_events",
        "at most 10 minutes, 40 tool calls and $0.50",
        "only lower the plan's limits",
        "at most 5 cases",
        '{input: "',
    ):
        assert text in research, text
    assert "- input: the example's input, as a string." not in research
    batch = generation_prompt(_task_prd(BATCH).model_dump(by_alias=True, mode="json"), "fits")
    assert "2 to 5" in batch and "{items: [" in batch
    from test_generate_static import PRD as CHAT

    chat = generation_prompt(CHAT, "fits")
    assert "kill_after_events" not in chat
    assert "- input: the example's input, as a string." in chat


# ---- fix round 1: effective limits, plan-shaped task validation, cancelled cases


def test_effective_limits_all_omitted_use_the_caps() -> None:
    from zerolag.generate.cases import effective_limits

    case = _parse(RESEARCH_CASES)[2]  # no limits
    got = effective_limits(case, RESEARCH)  # plan defaults: 30 min, 150 calls, $2
    assert (got.time_minutes, got.tool_calls, got.cost_usd) == (10, 40, 0.5)


def test_effective_limits_partial() -> None:
    from zerolag.generate.cases import effective_limits

    case = _parse(_one("  limits: {tool_calls: 12}\n"))[0]
    got = effective_limits(case, RESEARCH)
    assert (got.time_minutes, got.tool_calls, got.cost_usd) == (10, 12, 0.5)


def test_effective_limits_plan_lower_than_caps_and_case_lower_than_plan() -> None:
    from zerolag.generate.cases import effective_limits

    plan = TaskPlan.model_validate(
        {"shape": "research", "limits": {"timeMinutes": 4, "toolCalls": 30, "costUsd": 0.2}}
    )
    case = _parse(_one("  limits: {tool_calls: 8, cost_usd: 0.1}\n"), task=plan)[0]
    got = effective_limits(case, plan)
    assert (got.time_minutes, got.tool_calls, got.cost_usd) == (4, 8, 0.1)


def test_malformed_batch_case_gets_a_batch_message() -> None:
    text = BATCH_CASES.replace('items: ["acme.com", "globex.com"], ', "")
    with pytest.raises(ValueError) as e:
        _parse(text, task=BATCH)
    assert str(e.value) == "Test case 1 is invalid at 'task.items': Field required"
    text = BATCH_CASES.replace('["acme.com", "globex.com"]', '"acme.com"')
    with pytest.raises(ValueError) as e:
        _parse(text, task=BATCH)
    assert str(e.value) == "Test case 1 is invalid at 'task.items': Input should be a valid list"


def test_malformed_research_case_gets_a_research_message() -> None:
    text = _one("").replace('task: {input: "q"}', 'task: {input: ""}')
    with pytest.raises(ValueError) as e:
        _parse(text)
    assert str(e.value).startswith("Test case 1 is invalid at 'task.input':")


def test_cancelled_case_has_no_checks() -> None:
    text = RESEARCH_CASES.replace(
        "  cancel_after_events: 2\n  checks: []\n",
        "  cancel_after_events: 2\n  checks: [{kind: contains, value: x}]\n",
    )
    with pytest.raises(ValueError) as e:
        _parse(text)
    assert (
        str(e.value)
        == "Test case 2 expects cancelled, and a cancelled case has no result to check."
    )


def test_prompt_says_omitted_limits_and_no_checks_for_cancelled() -> None:
    from zerolag.builder.prompt import generation_prompt

    text = generation_prompt(_task_prd().model_dump(by_alias=True, mode="json"), "fits")
    assert "A limit left out is the lower of the plan's and these caps." in text
    assert "- checks: 1 to 10 checks (none for a cancelled case) that turn" in text
    from test_generate_static import PRD as CHAT

    assert "- checks: 1 to 10 checks that turn" in generation_prompt(CHAT, "fits")
