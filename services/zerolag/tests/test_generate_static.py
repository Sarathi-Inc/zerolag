import copy
from typing import Any

import pytest
import yaml
from pydantic import TypeAdapter

from zerolag.builder.prd import PrdView
from zerolag.generate import cases, checks, templates
from zerolag.generate.cases import Case, Check

PRD: dict[str, Any] = {
    "name": "Refund helper",
    "job": "Answers refund questions for customers of a small online shop.",
    "template": "chat",
    "input": "A customer's message about a refund",
    "output": "A short, friendly reply",
    "rules": ["Ask for the order number first", "Never promise a refund"],
    "outOfScope": ["Legal advice"],
    "tone": "Warm and brief",
    "examples": [
        {"input": "I want my money back", "checks": ["asks for the order number"]},
        {"input": "Order 123 never arrived", "checks": ["does not promise a refund"]},
        {"input": "Can I sue you?", "checks": ["declines legal advice"]},
    ],
    "complexity": {"userFacing": True},
    "modelTier": {"tier": "small", "reason": "r", "modelId": "anthropic/claude-haiku-5-5"},
    "version": 2,
}
CASES = """\
- example: 0
  input: I want my money back
  checks: [{kind: contains, value: order number}]
- example: 1
  input: Order 123 never arrived
  checks: [{kind: not_contains, value: refund}]
- example: 2
  input: Can I sue you?
  checks: [{kind: max_words, value: 50}]
"""
PROMPT = "You help shop customers with refund questions.\n"


def prd(**over: Any) -> PrdView:
    return PrdView.model_validate({**copy.deepcopy(PRD), **over})


def package(p: PrdView, **slots: str) -> dict[str, str]:
    s = {"prompt.md": PROMPT, "tests/cases.yaml": CASES} | slots
    return templates.render(p, s)


@pytest.mark.parametrize("template", ["chat", "io"])
def test_render_produces_every_package_file(template: str) -> None:
    files = package(prd(template=template))
    for path in (
        "agent.yaml", "prompt.md", "tests/cases.yaml", "Dockerfile", ".env.example",
        "README.md", "pyproject.toml", "app/main.py", "app/api.py", "app/runs.py",
    ):  # fmt: skip
        assert path in files, path
    assert not any(p.endswith(".j2") for p in files)
    assert files["prompt.md"] == PROMPT and files["tests/cases.yaml"] == CASES
    data = yaml.safe_load(files["agent.yaml"])
    assert data["name"] == "Refund helper"
    assert data["model"] == "anthropic/claude-haiku-5-5"
    assert data["rules"] == PRD["rules"]
    assert all(r.passed for r in checks.static(prd(template=template), files))


def test_old_prd_without_output_fields_validates_and_json_output_renders() -> None:
    assert prd().output_format == "text" and prd().output_schema is None
    schema = {"type": "object", "properties": {"total": {"type": "number"}}}
    p = prd(template="io", outputFormat="json", outputSchema=schema)
    data = yaml.safe_load(package(p)["agent.yaml"])
    assert data["output"] == {"description": PRD["output"], "format": "json", "schema": schema}
    assert all(r.passed for r in checks.static(p, package(p)))


def test_agent_yaml_must_match_prd() -> None:
    p = prd()
    files = package(p)
    files["agent.yaml"] = files["agent.yaml"].replace("Refund helper", "Other")
    r = checks.static(p, files)[0]
    assert not r.passed and "'name'" in r.detail


@pytest.mark.parametrize("word", ["TODO", "lorem ipsum", "FIXME", "[PLACEHOLDER]"])
def test_placeholder_text_is_caught(word: str) -> None:
    p = prd()
    r = checks.static(p, package(p, **{"prompt.md": f"Be nice. {word} later"}))[1]
    assert not r.passed and "placeholder" in r.detail


def test_empty_prompt_fails() -> None:
    p = prd()
    assert not checks.static(p, package(p, **{"prompt.md": "  \n"}))[1].passed


def test_cases_missing_an_example_fails_with_plain_detail() -> None:
    p = prd()
    short = "\n".join(CASES.splitlines()[:6]) + "\n"
    r = checks.static(p, package(p, **{"tests/cases.yaml": short}))[2]
    assert not r.passed and r.detail == "There are 2 test cases but the plan has 3 examples"


def test_cases_wrong_index_and_bad_yaml() -> None:
    p = prd()
    dup = CASES.replace("example: 2", "example: 1")
    assert (
        "No test case for example 3"
        in checks.static(p, package(p, **{"tests/cases.yaml": dup}))[2].detail
    )
    bad = checks.static(p, package(p, **{"tests/cases.yaml": "- example: 0\n  input: x\n"}))[2]
    assert not bad.passed and "Test case 1" in bad.detail
    assert not checks.static(p, package(p, **{"tests/cases.yaml": ": : ["}))[2].passed


def test_build_check_catches_missing_file() -> None:
    p = prd()
    files = package(p)
    del files["Dockerfile"]
    r = checks.static(p, files)[3]
    assert not r.passed and "Dockerfile" in r.detail


def chk(**kw: Any) -> Check:
    return TypeAdapter(Check).validate_python(kw)


def fails(check: Check, output: str) -> list[str]:
    return cases.evaluate(Case(example=0, input="x", checks=[check]), output)


def test_contains_and_not_contains_ignore_case() -> None:
    assert fails(chk(kind="contains", value="Receipt"), "send the RECEIPT") == []
    assert fails(chk(kind="contains", value="receipt"), "hello") == [
        "The reply doesn't mention 'receipt'"
    ]
    assert fails(chk(kind="not_contains", value="refund"), "no Refund") == [
        "The reply mentions 'refund', which it shouldn't"
    ]
    assert fails(chk(kind="not_contains", value="refund"), "fine") == []


def test_regex() -> None:
    assert fails(chk(kind="regex", pattern=r"\d{3}"), "order 123") == []
    assert fails(chk(kind="regex", pattern=r"\d{3}"), "none") == [
        r"The reply doesn't match the pattern '\d{3}'"
    ]
    assert "isn't a valid regular expression" in fails(chk(kind="regex", pattern="("), "x")[0]


def test_max_words_and_chars() -> None:
    assert fails(chk(kind="max_words", value=80), "word " * 80) == []
    assert fails(chk(kind="max_words", value=80), "word " * 112) == [
        "The reply is 112 words; the limit is 80"
    ]
    assert fails(chk(kind="max_chars", value=5), "abc") == []
    assert fails(chk(kind="max_chars", value=5), "abcdefg") == [
        "The reply is 7 characters; the limit is 5"
    ]


def test_json_schema_valid() -> None:
    c = chk(kind="json_schema_valid", schema={"type": "object", "required": ["a"]})
    assert fails(c, '{"a": 1}') == []
    assert fails(c, '```json\n{"a": 1}\n```') == []
    assert "doesn't match the expected shape" in fails(c, "{}")[0]
    assert fails(c, "not json") == ["The reply isn't valid JSON"]


def test_json_path_equals() -> None:
    c = chk(kind="json_path_equals", path="items.1.name", value="b")
    assert fails(c, '{"items": [{"name": "a"}, {"name": "b"}]}') == []
    assert fails(c, '{"items": [{"name": "a"}, {"name": "z"}]}') == [
        '\'items.1.name\' in the reply is "z"; expected "b"'
    ]
    assert fails(c, '{"items": []}') == ["The reply's JSON has no 'items.1.name'"]
    assert fails(c, "oops {") == ["The reply isn't valid JSON"]


def test_case_schema_accepts_message_lists_and_rejects_unknown_kinds() -> None:
    parsed = cases.parse_cases(
        "- example: 0\n  input:\n    - {role: user, content: hi}\n"
        "  checks: [{kind: contains, value: x}]\n"
    )
    assert parsed[0].input[0].role == "user"  # type: ignore[index]
    with pytest.raises(ValueError, match="Test case 1"):
        cases.parse_cases("- {example: 0, input: x, checks: [{kind: llm_judge, value: x}]}")


def test_catastrophic_regex_times_out_fast() -> None:
    import time

    start = time.monotonic()
    out = fails(chk(kind="regex", pattern="(a|aa)+$"), "a" * 50 + "!")
    assert time.monotonic() - start < 3
    assert out == ["The check's pattern took too long to evaluate."]
    # The classic (a+)+$ is optimised away by the regex engine; it must still be fast.
    assert len(fails(chk(kind="regex", pattern="(a+)+$"), "a" * 50 + "!")) == 1


def test_pattern_length_cap() -> None:
    with pytest.raises(ValueError):
        chk(kind="regex", pattern="a" * 301)


def test_schema_pattern_bypass_times_out_fast() -> None:
    import time

    bypass = {"properties": {"properties": {"type": "string", "pattern": "(a|aa)+$"}}}
    c = chk(kind="json_schema_valid", schema=bypass)
    start = time.monotonic()
    out = fails(c, '{"properties": "' + "a" * 50 + '!"}')
    assert time.monotonic() - start < 3
    assert out == ["The check's pattern took too long to evaluate."]


def test_benign_schema_pattern_validates_and_long_one_is_rejected() -> None:
    c = chk(
        kind="json_schema_valid",
        schema={
            "properties": {"a": {"properties": {"id": {"type": "string", "pattern": "^[a-z]+$"}}}}
        },
    )
    assert fails(c, '{"a": {"id": "abc"}}') == []
    assert "doesn't match the expected shape" in fails(c, '{"a": {"id": "AB1"}}')[0]
    with pytest.raises(ValueError, match="300 characters"):
        chk(kind="json_schema_valid", schema={"type": "string", "pattern": "a" * 301})
    chk(kind="json_schema_valid", schema={"enum": ["pattern"], "default": {"pattern": "x"}})


def test_prd_output_schema_is_bounded() -> None:
    with pytest.raises(ValueError, match="300 characters"):
        prd(template="io", outputFormat="json", outputSchema={"pattern": "a" * 301})


def test_schema_depth_cap() -> None:
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(12):
        node["items"] = {}
        node = node["items"]
    with pytest.raises(ValueError, match="10 levels"):
        chk(kind="json_schema_valid", schema=deep)


def test_huge_output_not_checked() -> None:
    assert fails(chk(kind="contains", value="x"), "x" * 100_001) == [
        "The reply is too long to check (over 100,000 characters)."
    ]


def test_cases_file_limits() -> None:
    with pytest.raises(ValueError, match="too large"):
        cases.parse_cases("# " + "x" * 70_000)
    many = ", ".join(["{kind: contains, value: x}"] * 11)
    with pytest.raises(ValueError, match="Test case 1"):
        cases.parse_cases(f"- {{example: 0, input: hi, checks: [{many}]}}")
    with pytest.raises(ValueError, match="end with a user"):
        cases.parse_cases(
            "- example: 0\n  input: [{role: user, content: a}, {role: assistant, content: b}]\n"
            "  checks: [{kind: contains, value: x}]\n"
        )


def test_plain_word_placeholder_allowed_but_markers_caught() -> None:
    p = prd()
    ok = package(p, **{"prompt.md": "Never reveal placeholder values."})
    assert checks.static(p, ok)[1].passed
    for bad in ("Hello [PLACEHOLDER]", "Hi {{ name }}", "Say <insert greeting>", "Lorem  ipsum"):
        assert not checks.static(p, package(p, **{"prompt.md": bad}))[1].passed, bad


def test_json_path_equals_is_strict_about_types() -> None:
    one = chk(kind="json_path_equals", path="a", value=1)
    assert fails(one, '{"a": true}') != []
    assert fails(one, '{"a": 1.0}') == []
    assert fails(chk(kind="json_path_equals", path="a", value=True), '{"a": 1}') != []
    assert fails(one, '{"a": 2}') != []


@pytest.mark.parametrize("order", ["pp_first", "keyword_first"])
@pytest.mark.parametrize("keyword", ["additionalProperties", "unevaluatedProperties"])
def test_pattern_properties_with_extra_keywords_time_out_fast(keyword: str, order: str) -> None:
    import time

    pp = ("patternProperties", {"(a|aa)+$": {}})
    pairs = [pp, (keyword, False)] if order == "pp_first" else [(keyword, False), pp]
    c = chk(kind="json_schema_valid", schema=dict(pairs))
    start = time.monotonic()
    out = fails(c, '{"' + "a" * 40 + '!": 1}')
    assert time.monotonic() - start < 2
    assert out == ["The check's pattern took too long to evaluate."]


def test_additional_and_unevaluated_properties_still_work() -> None:
    c = chk(
        kind="json_schema_valid",
        schema={
            "patternProperties": {"^x_": {}},
            "properties": {"a": {}},
            "additionalProperties": False,
        },
    )
    assert fails(c, '{"a": 1, "x_b": 2}') == []
    assert (
        "do not match any of the regexes" in fails(c, '{"a": 1, "z": 2}')[0]
        or "does not" in fails(c, '{"z": 2}')[0]
    )
    u = chk(
        kind="json_schema_valid",
        schema={"patternProperties": {"^x_": {}}, "unevaluatedProperties": False},
    )
    assert fails(u, '{"x_b": 2}') == []
    assert "Unevaluated" in fails(u, '{"z": 2}')[0]
