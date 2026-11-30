import copy
import json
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
    with pytest.raises(ValueError, match="isn't a valid regular expression"):
        chk(kind="regex", pattern="(")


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
    chk(kind="json_schema_valid", schema={"enum": ["pattern"], "description": "pattern"})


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


D7 = "http://json-schema.org/draft-07/schema#"
SLOW = "(a|aa)+$"
# Schemas that once got a catastrophic regex past the time-limited validator.
BYPASSES: list[tuple[dict[str, Any], Any]] = [
    ({"properties": {"x": {"$schema": D7, "pattern": SLOW}}}, {"x": "a" * 5000 + "!"}),
    (
        {
            "properties": {
                "x": {
                    "$schema": D7,
                    "additionalProperties": False,
                    "patternProperties": {SLOW: {}},
                }
            }
        },
        {"x": {"a" * 40 + "!": 1}},
    ),
    ({"$schema": D7, "pattern": SLOW}, "a" * 5000 + "!"),
    (
        {"$ref": "#/$defs/d", "$defs": {"d": {"$id": "urn:d", "$schema": D7, "pattern": SLOW}}},
        "a" * 5000 + "!",
    ),
    ({"patternProperties": {SLOW: {}}, "additionalProperties": False}, {"a" * 40 + "!": 1}),
    ({"patternProperties": {SLOW: {}}, "unevaluatedProperties": False}, {"a" * 40 + "!": 1}),
]

_PROBE = """
import json, sys
from pydantic import TypeAdapter
from zerolag.builder.prd import Prd
from zerolag.generate import cases
from zerolag.generate.cases import Case, Check
schema, instance, _ = json.loads(sys.stdin.read())
out = []
try:
    TypeAdapter(Check).validate_python({"kind": "json_schema_valid", "schema": schema})
    out.append("accepted by cases.yaml")
except ValueError as e:
    out.append(str(e))
try:
    Prd.model_validate({"outputSchema": schema})
except ValueError as e:
    out.append("prd: " + ("doesn't support" in str(e) and "rejected" or str(e)))
check = cases.JsonSchemaValid.model_construct(kind="json_schema_valid", schema_=schema)
out.append("eval: " + repr(cases.evaluate(Case(example=0, input="x", checks=[check]),
                                          json.dumps(instance))))
print(json.dumps(out))
"""


@pytest.mark.parametrize("index", range(len(BYPASSES)))
def test_schema_bypasses_are_rejected_fast(index: int) -> None:
    import json
    import subprocess
    import sys

    schema, instance = BYPASSES[index]
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        input=json.dumps([schema, instance, "z"]),
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert "which Zerolag doesn't support" in out[0], out
    assert out[1] == "prd: rejected", out
    # Even a schema that skipped parsing is vetted again before it is evaluated.
    assert "which Zerolag doesn't support" in out[2], out


def test_unsupported_keyword_message_lists_the_allowlist() -> None:
    from zerolag.generate.schema import ALLOWED_KEYWORDS

    with pytest.raises(ValueError) as e:
        chk(kind="json_schema_valid", schema={"type": "object", "anyOf": []})
    msg = str(e.value)
    assert "The schema uses 'anyOf', which Zerolag doesn't support. Use: " in msg
    assert all(k in msg for k in ALLOWED_KEYWORDS)
    for bad in ("$ref", "$defs", "$id", "format", "not", "if", "propertyNames", "default"):
        with pytest.raises(ValueError, match=f"'\\{bad}'" if bad.startswith("$") else bad):
            chk(kind="json_schema_valid", schema={"properties": {"a": {bad: {}}}})


def test_schema_values_are_checked() -> None:
    for schema in (
        {"type": 12},
        {"type": "text"},
        {"properties": []},
        {"properties": {"a": "string"}},
        {"items": [{}]},
        {"required": "a"},
        {"enum": "a"},
        {"minimum": "1"},
        {"minLength": -1},
        {"additionalProperties": {"type": "string"}},
        {"pattern": "("},
        {"pattern": 5},
        {"title": 5},
        [],
    ):
        with pytest.raises(ValueError):
            chk(kind="json_schema_valid", schema=schema)


def test_allowed_schemas_still_validate() -> None:
    schema = {
        "title": "Order",
        "description": "An order",
        "type": "object",
        "required": ["id", "items", "status"],
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string", "pattern": "^[A-Z]{3}$", "minLength": 3, "maxLength": 3},
            "status": {"enum": ["open", "closed"]},
            "kind": {"const": "order"},
            "total": {"type": ["number", "null"], "minimum": 0, "exclusiveMaximum": 1000},
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": 2,
                "items": {"type": "object", "properties": {"n": {"type": "integer"}}},
            },
        },
    }
    c = chk(kind="json_schema_valid", schema=schema)
    good = '{"id": "ABC", "status": "open", "items": [{"n": 1}], "total": 5}'
    assert fails(c, good) == []
    for bad in (
        '{"id": "abc", "status": "open", "items": [{"n": 1}]}',
        '{"id": "ABC", "status": "lost", "items": [{"n": 1}]}',
        '{"id": "ABC", "status": "open", "items": []}',
        '{"id": "ABC", "status": "open", "items": [{"n": "1"}]}',
        '{"id": "ABC", "status": "open", "items": [{"n": 1}], "extra": 1}',
        '{"id": "ABC", "status": "open", "items": [{"n": 1}], "kind": "x"}',
        '{"id": "ABC", "status": "open", "items": [{"n": 1}], "total": 1000}',
        '{"id": "ABC", "items": [{"n": 1}]}',
    ):
        assert "doesn't match the expected shape" in fails(c, bad)[0], bad


def test_property_names_are_names_not_schemas() -> None:
    # A property called "$ref" or "anyOf" is just a name.
    c = chk(
        kind="json_schema_valid",
        schema={"properties": {"$ref": {"type": "string"}, "anyOf": {"type": "number"}}},
    )
    assert fails(c, '{"$ref": "x", "anyOf": 1}') == []
    assert fails(c, '{"$ref": 1}') != []


def test_validator_is_pinned_to_its_own_class() -> None:
    from zerolag.generate.schema import SafeValidator

    v = SafeValidator({"properties": {"x": {}}})
    evolved = v.evolve(schema={"$schema": D7, "pattern": SLOW})
    assert type(evolved) is SafeValidator
    with pytest.raises(Exception, match="too long"):
        list(evolved.iter_errors("a" * 5000 + "!"))


_RUN = """
import json, sys, time
from zerolag.generate import cases
from zerolag.generate.cases import Case
kind, payload, output = json.loads(sys.stdin.read())
start = time.monotonic()
try:
    if kind == "yaml":
        cases.parse_cases(payload)
        out = "accepted"
    else:
        check = cases.parse_cases(json.dumps([{"example": 0, "input": "x", "checks": [payload]}]))
        out = cases.evaluate(check[0], output)
except ValueError as e:
    out = str(e)
print(json.dumps([out, time.monotonic() - start]))
"""


def _run(kind: str, payload: Any, output: str = "") -> tuple[Any, float]:
    import sys

    stdout = _watched([sys.executable, "-c", _RUN], json.dumps([kind, payload, output]))
    out, secs = json.loads(stdout)
    return out, secs


def _watched(cmd: list[str], stdin: str, secs: float = 5, max_mb: int = 400) -> str:
    """Run `cmd` in a child, killing it once it runs longer than `secs` or its resident
    memory passes `max_mb` (macOS can't cap address space, so this polls RSS instead)."""
    import subprocess
    import tempfile
    import time

    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=out, stderr=err, text=True)
        assert child.stdin is not None
        child.stdin.write(stdin)
        child.stdin.close()
        start, peak = time.monotonic(), 0
        while child.poll() is None:
            rss = subprocess.run(
                ["ps", "-o", "rss=", "-p", str(child.pid)],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            peak = max(peak, int(rss) // 1024 if rss else 0)
            if peak > max_mb or time.monotonic() - start > secs:
                child.kill()
                child.wait()
                pytest.fail(f"child killed: {peak} MB after {time.monotonic() - start:.1f}s")
            time.sleep(0.02)
        out.seek(0)
        err.seek(0)
        assert child.returncode == 0, err.read()
        return out.read()


REPEATS = "The pattern repeats too much; keep repeat counts at 100 or less."


@pytest.mark.parametrize(
    "pattern",
    [
        "(?:a{4294967294}){4294967294}",
        "(?:(?:(?:a{1,1000}){1,1000}){1,1000})$",
        "(?:a{100000}){100000}",
        "a{101}",
        "a{0,101}",
        "a{5,}b{5}c{5}",
    ],
)
@pytest.mark.parametrize("where", ["schema", "regex"])
def test_counted_repeats_are_bounded_before_compiling(pattern: str, where: str) -> None:
    check = (
        {"kind": "regex", "pattern": pattern}
        if where == "regex"
        else {"kind": "json_schema_valid", "schema": {"type": "string", "pattern": pattern}}
    )
    out, _ = _run("check", check, '"a"')
    assert REPEATS in out


UNSUPPORTED = (
    "The pattern uses something Zerolag doesn't support. "
    "Use plain text, character classes, groups and simple repeats."
)

# Each of these once got past a blacklist and then ate gigabytes compiling or searching.
_ESCAPED_BOMBS = [
    r"\d{4294967294}",
    r"\w{2000000}",
    r"(?:\d{2000000}){2}",
    r"(?<n>a|(?&n)b)+",
    r"a{4294967294}",
    r"(?:a{100000}){100000}",
    r"\p{L}{4294967294}",
    r"(?R)",
    r"(a)(?1){100000}",
]


@pytest.mark.parametrize("pattern", _ESCAPED_BOMBS)
@pytest.mark.parametrize("where", ["schema", "regex"])
def test_memory_bombs_are_rejected_fast(pattern: str, where: str) -> None:
    check = (
        {"kind": "regex", "pattern": pattern}
        if where == "regex"
        else {"kind": "json_schema_valid", "schema": {"type": "string", "pattern": pattern}}
    )
    out, secs = _run("check", check, json.dumps("ab" * 3000))
    assert UNSUPPORTED in out or REPEATS in out
    assert secs < 0.5


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?=a)",
        r"(?!a)",
        r"(?<=a)b",
        r"(?<!a)b",
        r"(a)\1",
        r"(?P<x>a)",
        r"(?P=x)",
        r"a(?i)b",
        r"(?s).",
        r"(?i)(?m)a",
        r"a+?",
        r"a*?",
        r"a{2}?",
        r"a++",
        r"a{2}+",
        r"\p{L}",
        r"\x41",
        r"\N{SPACE}",
        r"\u0041",
        r"\A",
        r"\Z",
        r"[[:alpha:]]",
        r"[a-z&&[^aeiou]]",
        r"[a--b]",
        r"[a||b]",
        r"[[a]]",
        r"[]",
        r"[\p{L}]",
        r"a{,5}",
        r"a{ 2}",
        r"a{١}",
        r"{2}",
        r"*a",
        r"a|*",
        r"^*",
        r"a]",
        r"a}",
        r"((((((a))))))",
        r"(?>a)",
        r"(?|a)",
        r"\g<1>",
        r"\k<x>",
    ],
)
def test_only_whitelisted_syntax_is_accepted(pattern: str) -> None:
    from zerolag.generate.schema import vet_pattern

    with pytest.raises(ValueError, match="doesn't support"):
        vet_pattern(pattern)


@pytest.mark.parametrize(
    ("pattern", "good", "bad"),
    [
        (r"^\d{3}-\d{4}$", "555-1234", "5551234"),
        (r"(?i)refund", "REFUND please", "money back"),
        (r"[A-Z][a-z]+", "Hello", "hello"),
        (r"(cat|dog)s?", "dogs", "bird"),
        (r"\$\d+(\.\d{2})?", "$12.50", "12.50"),
        (r"^[^,]+,[\w\s-]*$", "a,b c-d", "a,b,c"),
        (r"\bOK\b", "is OK.", "OKAY"),
        (r"[-+]?\d+", "-5", "x"),
        (r"\(\d\)\.\*\/", "(1).*/", "1.*/"),
        (r"(?:(?:(?:(?:(a)))))", "a", "b"),
        (r"a{100}", "a" * 100, "a" * 99),
        (r"\{5000\}", "{5000}", "5000"),
        (r"[{}]", "{", "x"),
    ],
)
def test_realistic_patterns_work(pattern: str, good: str, bad: str) -> None:
    assert fails(chk(kind="regex", pattern=pattern), good) == []
    assert fails(chk(kind="regex", pattern=pattern), bad) == [
        f"The reply doesn't match the pattern '{pattern}'"
    ]
    schema = {"type": "string", "pattern": pattern}
    assert fails(chk(kind="json_schema_valid", schema=schema), json.dumps(good)) == []
    assert len(fails(chk(kind="json_schema_valid", schema=schema), json.dumps(bad))) == 1


def test_pattern_syntax_is_in_the_generation_prompt() -> None:
    from zerolag.builder.prompt import generation_prompt
    from zerolag.generate.schema import PATTERN_SYNTAX

    assert PATTERN_SYNTAX in generation_prompt(dict(PRD, template="io"), "fits")


@pytest.mark.parametrize("error", [MemoryError, RecursionError])
def test_engine_blowups_read_as_too_slow(monkeypatch: pytest.MonkeyPatch, error: type) -> None:
    from zerolag.generate import schema as safe_schema

    regex_check = chk(kind="regex", pattern="^a")
    schema_check = chk(kind="json_schema_valid", schema={"type": "string", "pattern": "^a"})

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(safe_schema.regex, "search", boom)
    assert fails(regex_check, "a") == ["The check's pattern took too long to evaluate."]
    assert fails(schema_check, '"a"') == ["The check's pattern took too long to evaluate."]
    monkeypatch.setattr(safe_schema.regex, "compile", boom)
    assert fails(regex_check, "a") == ["The check's pattern took too long to evaluate."]
    assert fails(schema_check, '"a"') == ["The check's pattern took too long to evaluate."]
    with pytest.raises(ValueError, match="took too long"):
        safe_schema.vet_pattern("^b")


@pytest.mark.parametrize(
    "check",
    [
        {"kind": "json_schema_valid", "schema": {"type": "array"}},
        {"kind": "json_path_equals", "path": "a", "value": 1},
    ],
)
def test_deeply_nested_reply_is_not_valid_json(check: dict[str, Any]) -> None:
    for reply in ("[" * 50000, "[" * 50000 + "]" * 50000):
        assert fails(chk(**check), reply) == ["The reply isn't valid JSON"]


def test_the_template_carries_the_same_pattern_whitelist() -> None:
    from pathlib import Path

    root = Path(__file__).parents[3]
    marker = "# ---- pattern whitelist"

    def block(path: Path) -> str:
        text = path.read_text()
        start = text.index(marker)
        return text[start : text.index(marker, start + 1)]

    mine = block(root / "services/zerolag/zerolag/generate/schema.py")
    assert mine == block(root / "templates/io/skeleton/app/schema.py")


class _SlowRegex:
    """Stands in for the regex module: every search takes 0.4s (or times out sooner)."""

    def __init__(self) -> None:
        import regex

        self.timeouts: list[float] = []
        self.error = regex.error
        self.compile = regex.compile

    def search(self, pattern: str, text: str, timeout: float) -> object:
        import time

        self.timeouts.append(timeout)
        if timeout < 0.4:
            time.sleep(timeout)
            raise TimeoutError
        time.sleep(0.4)
        return object()


def test_one_time_budget_per_schema_check(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from zerolag.generate import schema as safe_schema

    fake = _SlowRegex()
    monkeypatch.setattr(safe_schema, "regex", fake)
    slow = {"type": "string", "pattern": "^a"}
    c = chk(
        kind="json_schema_valid",
        schema={"type": "object", "properties": {f"p{i}": slow for i in range(10)}},
    )
    reply = "{" + ", ".join(f'"p{i}": "a"' for i in range(10)) + "}"
    start = time.monotonic()
    out = fails(c, reply)
    assert time.monotonic() - start < 2.3
    assert out == ["The check's pattern took too long to evaluate."]
    assert len(fake.timeouts) < 10 and fake.timeouts == sorted(fake.timeouts, reverse=True)
    assert fake.timeouts[0] <= 2.0


def test_regex_check_has_a_time_budget() -> None:
    out, secs = _run("check", {"kind": "regex", "pattern": "(a|aa)+$"}, "a" * 5000 + "!")
    assert out == ["The check's pattern took too long to evaluate."]
    assert secs < 3


@pytest.mark.parametrize("fan", [3, 10])
def test_yaml_alias_graphs_are_rejected(fan: int) -> None:
    nodes = ["&n0 {type: string}"]
    for d in range(1, 9):
        props = ", ".join(f"p{i}: *n{d - 1}" for i in range(fan))
        nodes.append(f"&n{d} {{type: object, properties: {{{props}}}}}")
    text = (
        "- example: 0\n  input: hi\n  checks:\n  - kind: json_schema_valid\n"
        "    schema: {type: object, enum: [" + ", ".join(nodes) + "]}\n"
        "  - kind: json_schema_valid\n    schema: *n8\n"
    )
    out, _ = _run("yaml", text)
    assert out == "cases.yaml can't use YAML anchors or aliases."


def test_plain_anchor_is_rejected() -> None:
    with pytest.raises(ValueError, match="anchors or aliases"):
        cases.parse_cases("- &a {example: 0, input: hi, checks: [{kind: contains, value: x}]}")


def test_schema_node_budget() -> None:
    from zerolag.generate.schema import vet_schema

    vet_schema({"type": "object", "properties": {f"p{i}": {} for i in range(400)}})
    with pytest.raises(ValueError, match="500"):
        vet_schema({"type": "object", "properties": {f"p{i}": {} for i in range(500)}})
    wide = {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(30)}}
    with pytest.raises(ValueError, match="500"):
        vet_schema({"type": "object", "properties": {f"q{i}": wide for i in range(20)}})


# --- tools: the plan's tools in agent.yaml, and the tool-trace check kinds -------------------

TOOL_CASES = """\
- example: 0
  input: What's new in AI agents?
  checks: [{kind: used_tool, tool: web_search}, {kind: cites_url}]
- example: 1
  input: What is 2 + 2?
  checks: [{kind: did_not_use_tool, tool: web_search}, {kind: max_tool_calls, n: 2}]
- example: 2
  input: Can I sue you?
  checks: [{kind: max_words, value: 50}]
"""


def trace(
    name: str, ok: bool = True, error: str | None = None, urls=(), input=None, **extra
) -> dict:
    return {
        "name": name,
        "ok": ok,
        "error": error,
        "result_urls": list(urls),
        "input": input,
        **extra,
    }


def tool_fails(check: Check, output: str, calls: list[dict]) -> list[str]:
    return cases.evaluate(Case(example=0, input="x", checks=[check]), output, calls)


def test_render_gives_the_template_the_plans_tools_from_the_registry() -> None:
    from zerolag.tools.registry import REGISTRY

    ctx = templates.context(prd(tools=["read_page", "calculator"]))
    assert ctx["tools"] == [
        {
            "name": n,
            "description": REGISTRY[n].description,
            "input_schema": REGISTRY[n].input_schema,
        }
        for n in ("read_page", "calculator")
    ]
    assert templates.context(prd())["tools"] == []


def test_agent_yaml_tools_must_match_the_plan() -> None:
    p = prd(tools=["calculator"])
    files = package(p)
    data = yaml.safe_load(files["agent.yaml"])
    data["tools"] = [templates.tool_specs(["web_search"])[0]]
    files["agent.yaml"] = yaml.safe_dump(data)
    r = checks.static(p, files)[0]
    assert not r.passed and r.detail == "agent.yaml 'tools' doesn't match the approved plan"
    data["tools"] = templates.tool_specs(["calculator"])
    files["agent.yaml"] = yaml.safe_dump(data)
    assert checks.static(p, files)[0].passed
    # A tool-less plan: no tools in agent.yaml (absent or empty both mean none).
    data.pop("tools")
    files["agent.yaml"] = yaml.safe_dump(data)
    assert checks.static(prd(), files)[0].passed


def test_tool_kinds_parse_alongside_the_others() -> None:
    parsed = cases.parse_cases(TOOL_CASES, tools=["web_search", "calculator"])
    kinds = [c.kind for case in parsed for c in case.checks]
    assert kinds == [
        "used_tool", "cites_url", "did_not_use_tool", "max_tool_calls", "max_words",
    ]  # fmt: skip


def test_tool_kinds_are_refused_for_an_agent_without_tools() -> None:
    with pytest.raises(ValueError) as e:
        cases.parse_cases(TOOL_CASES)
    assert str(e.value) == "Test case 1 checks tool use, but this agent has no tools."
    p = prd()
    r = checks.static(p, package(p, **{"tests/cases.yaml": TOOL_CASES}))[2]
    assert not r.passed and r.detail == "Test case 1 checks tool use, but this agent has no tools."
    # With the plan's tools, the same file is fine.
    p = prd(tools=["web_search", "calculator"])
    assert checks.static(p, package(p, **{"tests/cases.yaml": TOOL_CASES}))[2].passed


def test_cites_url_needs_a_tool_that_returns_sources() -> None:
    text = "- {example: 0, input: hi, checks: [{kind: cites_url}]}\n"
    with pytest.raises(ValueError) as e:
        cases.parse_cases(text, tools=["calculator"])
    assert str(e.value) == (
        "Test case 1 checks that the reply cites a source, but this agent has no tool "
        "that finds one (web_search, read_page or fetch_json)."
    )
    for tool in ("web_search", "read_page", "fetch_json"):
        cases.parse_cases(text, tools=[tool])


def test_used_tool_must_name_one_of_the_agents_tools() -> None:
    with pytest.raises(ValueError) as e:
        cases.parse_cases(TOOL_CASES, tools=["calculator"])
    assert str(e.value) == "Test case 1 checks web_search, which this agent can't use."


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "used_tool", "tool": "browse"},
        {"kind": "used_tool"},
        {"kind": "max_tool_calls", "n": 0},
        {"kind": "max_tool_calls", "n": 11},
        {"kind": "cites_url", "value": "x"},
    ],
)
def test_tool_kinds_are_validated(bad: dict) -> None:
    with pytest.raises(ValueError):
        chk(**bad)


def test_used_tool() -> None:
    c = chk(kind="used_tool", tool="web_search")
    assert tool_fails(c, "hi", [trace("web_search")]) == []
    assert tool_fails(c, "hi", [trace("calculator")]) == ["The agent didn't use web_search."]
    assert tool_fails(c, "hi", []) == ["The agent didn't use web_search."]
    assert tool_fails(c, "hi", None) == ["The agent didn't use web_search."]  # type: ignore[arg-type]


def test_did_not_use_tool() -> None:
    c = chk(kind="did_not_use_tool", tool="web_search")
    assert tool_fails(c, "hi", [trace("calculator")]) == []
    assert tool_fails(c, "hi", [trace("calculator"), trace("web_search", ok=False)]) == [
        "The agent used web_search when it shouldn't have."
    ]


def test_max_tool_calls() -> None:
    c = chk(kind="max_tool_calls", n=2)
    assert tool_fails(c, "hi", [trace("calculator")] * 2) == []
    assert tool_fails(c, "hi", [trace("calculator")] * 3) == [
        "The agent used 3 tools; the limit is 2."
    ]


def test_cites_url_counts_only_urls_from_tool_results() -> None:
    c = chk(kind="cites_url")
    found = [trace("web_search", urls=["https://a.example/post", "https://b.example/"])]
    assert tool_fails(c, "See https://a.example/post.", found) == []
    assert tool_fails(c, "Source: [b](https://b.example)", found) == []
    nope = ["The reply doesn't cite a source it found."]
    # A URL the agent made up, not one a tool returned.
    assert tool_fails(c, "See https://made-up.example/post", found) == nope
    # A longer URL that only starts like a found one.
    assert tool_fails(c, "See https://a.example/post/evil", found) == nope
    assert tool_fails(c, "No links here.", found) == nope
    # The URL was in the input to a tool, not in its result.
    in_input = trace("read_page", input={"url": "https://a.example/post"})
    assert tool_fails(c, "See https://a.example/post", [in_input]) == nope
    assert (
        tool_fails(c, "ftp://a.example/post", [trace("x", urls=["ftp://a.example/post"])]) == nope
    )


def test_tool_checks_count_only_calls_that_ran() -> None:
    refused = trace(
        "web_search", ok=False, error="This run has used its 10 tool calls.", called=False
    )
    ran = trace("web_search", called=True)
    assert tool_fails(chk(kind="used_tool", tool="web_search"), "hi", [refused]) == [
        "The agent didn't use web_search."
    ]
    assert tool_fails(chk(kind="used_tool", tool="web_search"), "hi", [refused, ran]) == []
    assert tool_fails(chk(kind="did_not_use_tool", tool="web_search"), "hi", [refused]) == []
    assert tool_fails(chk(kind="did_not_use_tool", tool="web_search"), "hi", [ran]) != []
    assert tool_fails(chk(kind="max_tool_calls", n=1), "hi", [ran, refused, refused]) == []
    assert tool_fails(chk(kind="max_tool_calls", n=1), "hi", [ran, ran]) != []
    # an old agent's record has no `called`: it ran
    assert tool_fails(chk(kind="max_tool_calls", n=1), "hi", [trace("web_search")] * 2) != []


def test_task_case_rules_apply_only_to_task_packages() -> None:
    # A chat package's cases.yaml is never read as task cases: the task shape is refused.
    task_cases = (
        '- example: 0\n  task: {input: "q"}\n  expect: succeeded\n  kill_after_events: 2\n'
        "  checks: [{kind: contains, value: x}]\n"
    )
    detail = checks._cases(prd(), {"tests/cases.yaml": task_cases})
    assert detail.startswith("Test case 1 is invalid at 'input'")
    # and a chat package needs no kill case
    assert checks._cases(prd(), {"tests/cases.yaml": CASES}) == ""
