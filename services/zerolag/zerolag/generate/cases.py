"""The test-case schema the model writes into tests/cases.yaml, and deterministic checks."""

import json
import re
import time
from collections.abc import Iterable, Sequence
from typing import Annotated, Any, Literal

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from zerolag.builder.prd import ToolName
from zerolag.generate import schema as safe_schema
from zerolag.generate.schema import (
    MAX_PATTERN,
    TIME_BUDGET,
    TIMEOUT_SENTENCE,
    vet_pattern,
    vet_schema,
)

MAX_OUTPUT_CHARS = 100_000
MAX_CASES_BYTES = 64 * 1024
MAX_CHECKS = 10
NO_ALIASES = "cases.yaml can't use YAML anchors or aliases."


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Contains(_Strict):
    kind: Literal["contains"]
    value: Annotated[str, Field(min_length=1)]


class NotContains(_Strict):
    kind: Literal["not_contains"]
    value: Annotated[str, Field(min_length=1)]


class Regex(_Strict):
    kind: Literal["regex"]
    pattern: Annotated[str, Field(min_length=1, max_length=MAX_PATTERN)]

    @field_validator("pattern")
    @classmethod
    def _bounded_pattern(cls, pattern: str) -> str:
        vet_pattern(pattern)
        return pattern


class MaxWords(_Strict):
    kind: Literal["max_words"]
    value: Annotated[int, Field(ge=1)]


class MaxChars(_Strict):
    kind: Literal["max_chars"]
    value: Annotated[int, Field(ge=1)]


class JsonSchemaValid(_Strict):
    kind: Literal["json_schema_valid"]
    schema_: dict[str, Any] = Field(alias="schema")

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("schema_")
    @classmethod
    def _safe_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        vet_schema(schema)
        return schema


class JsonPathEquals(_Strict):
    kind: Literal["json_path_equals"]
    path: Annotated[str, Field(min_length=1)]
    value: Any


# Tool-trace kinds: checked against the tools the run called (through the gateway).
MAX_TOOL_CALLS = 10


class UsedTool(_Strict):
    kind: Literal["used_tool"]
    tool: ToolName


class DidNotUseTool(_Strict):
    kind: Literal["did_not_use_tool"]
    tool: ToolName


class CitesUrl(_Strict):
    kind: Literal["cites_url"]


class MaxToolCalls(_Strict):
    kind: Literal["max_tool_calls"]
    n: Annotated[int, Field(ge=1, le=MAX_TOOL_CALLS)]


TOOL_KINDS = (UsedTool, DidNotUseTool, CitesUrl, MaxToolCalls)

Check = Annotated[
    Contains
    | NotContains
    | Regex
    | MaxWords
    | MaxChars
    | JsonSchemaValid
    | JsonPathEquals
    | UsedTool
    | DidNotUseTool
    | CitesUrl
    | MaxToolCalls,
    Field(discriminator="kind"),
]


class Message(_Strict):
    role: Literal["user", "assistant"]
    content: Annotated[str, Field(min_length=1)]


class Case(_Strict):
    example: Annotated[int, Field(ge=0)]
    input: Annotated[str, Field(min_length=1)] | Annotated[list[Message], Field(min_length=1)]
    checks: Annotated[list[Check], Field(min_length=1, max_length=MAX_CHECKS)]

    @model_validator(mode="after")
    def _ends_with_user(self) -> "Case":
        if isinstance(self.input, list) and self.input[-1].role != "user":
            raise ValueError("The conversation must end with a user message")
        return self


def parse_cases(text: str, tools: Sequence[str] = ()) -> list[Case]:
    """Parse a cases.yaml for an agent with `tools`; raises ValueError with a plain
    message. Tool-trace checks need tools, and `used_tool` one the agent has."""
    if len(text.encode()) > MAX_CASES_BYTES:
        raise ValueError("tests/cases.yaml is too large (over 64 KB)")
    try:
        data = yaml.load(text, Loader=_NoAliasLoader)
    except yaml.YAMLError:
        raise ValueError("tests/cases.yaml is not valid YAML") from None
    if not isinstance(data, list) or not data:
        raise ValueError("tests/cases.yaml must be a list of test cases")
    cases: list[Case] = []
    for i, item in enumerate(data, 1):
        try:
            cases.append(Case.model_validate(item))
        except ValidationError as e:
            first = e.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise ValueError(f"Test case {i} is invalid at '{where}': {first['msg']}") from None
        _vet_tool_checks(i, cases[-1], tools)
    return cases


SOURCE_TOOLS = ("web_search", "read_page", "fetch_json")


def _vet_tool_checks(i: int, case: Case, tools: Sequence[str]) -> None:
    for check in case.checks:
        if not isinstance(check, TOOL_KINDS):
            continue
        if not tools:
            raise ValueError(f"Test case {i} checks tool use, but this agent has no tools.")
        if isinstance(check, UsedTool) and check.tool not in tools:
            raise ValueError(f"Test case {i} checks {check.tool}, which this agent can't use.")
        if isinstance(check, CitesUrl) and not set(SOURCE_TOOLS) & set(tools):
            raise ValueError(
                f"Test case {i} checks that the reply cites a source, but this agent has no "
                "tool that finds one (web_search, read_page or fetch_json)."
            )


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses anchors and aliases, so a small file can't expand into a huge
    (or shared) graph."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise ValueError(NO_ALIASES)
        return super().compose_node(parent, index)


def _walk(data: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(data, list):
            data = data[int(part)]
        elif isinstance(data, dict):
            data = data[part]
        else:
            raise KeyError(part)
    return data


def _same(a: Any, b: Any) -> bool:
    """Strict equality: true is not 1; 1 equals 1.0."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    return a == b and (type(a) is type(b) or {type(a), type(b)} <= {int, float})


def _json(output: str) -> Any:
    text = output.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    try:
        return json.loads(fenced.group(1) if fenced else text)
    except RecursionError:  # nested too deeply to parse
        raise ValueError("The reply isn't valid JSON") from None


_URL = re.compile(r"https?://[^\s<>\"'`()\[\]{}]+", re.IGNORECASE)


def _norm_url(url: str) -> str:
    return url.rstrip(".,;:!?*_").rstrip("/")


def urls_in(text: str) -> set[str]:
    """The http(s) URLs in `text`, without trailing punctuation or a trailing slash."""
    return {u for m in _URL.finditer(text) if (u := _norm_url(m.group(0)))}


def _trace_urls(trace: Iterable[dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    for call in trace:
        for url in call.get("result_urls") or ():
            if isinstance(url, str):
                found |= urls_in(url)
    return found


def _tool_check(check: Check, output: str, trace: list[dict[str, Any]]) -> str | None:
    # only calls that ran count: a refused call (limit, deadline, unknown tool, bad input)
    # didn't use the tool. Agents from before `called` was recorded ran every call they list.
    used = [c.get("name") for c in trace if c.get("called") is not False]
    match check:
        case UsedTool():
            if check.tool not in used:
                return f"The agent didn't use {check.tool}."
        case DidNotUseTool():
            if check.tool in used:
                return f"The agent used {check.tool} when it shouldn't have."
        case MaxToolCalls():
            if len(used) > check.n:
                return f"The agent used {len(used)} tools; the limit is {check.n}."
        case CitesUrl():
            if not urls_in(output) & _trace_urls(trace):
                return "The reply doesn't cite a source it found."
    return None


def _check(check: Check, output: str) -> str | None:
    match check:
        case Contains():
            if check.value.lower() not in output.lower():
                return f"The reply doesn't mention '{check.value}'"
        case NotContains():
            if check.value.lower() in output.lower():
                return f"The reply mentions '{check.value}', which it shouldn't"
        case Regex():
            try:
                found = safe_schema.search(check.pattern, output, time.monotonic() + TIME_BUDGET)
            except TimeoutError:
                return TIMEOUT_SENTENCE
            except ValueError as e:
                return str(e)
            if not found:
                return f"The reply doesn't match the pattern '{check.pattern}'"
        case MaxWords():
            words = len(output.split())
            if words > check.value:
                return f"The reply is {words} words; the limit is {check.value}"
        case MaxChars():
            chars = len(output)
            if chars > check.value:
                return f"The reply is {chars} characters; the limit is {check.value}"
        case JsonSchemaValid():
            try:
                data = _json(output)
            except ValueError:
                return "The reply isn't valid JSON"
            try:
                errors = safe_schema.validate(check.schema_, data)
            except safe_schema.PatternTooSlow:  # out of memory or stack compiling a pattern
                return TIMEOUT_SENTENCE
            except ValueError as e:  # an unsupported schema (vetted again here, defensively)
                return str(e)
            except jsonschema.ValidationError as e:  # a pattern that couldn't be evaluated
                return e.message
            if errors:
                e = jsonschema.exceptions.best_match(errors)
                where = ".".join(str(p) for p in e.absolute_path)
                at = f" at '{where}'" if where else ""
                return f"The reply's JSON doesn't match the expected shape{at}: {e.message}"
        case JsonPathEquals():
            try:
                data = _json(output)
            except ValueError:
                return "The reply isn't valid JSON"
            try:
                actual = _walk(data, check.path)
            except (KeyError, IndexError, ValueError):
                return f"The reply's JSON has no '{check.path}'"
            if not _same(actual, check.value):
                return (
                    f"'{check.path}' in the reply is {json.dumps(actual)}; "
                    f"expected {json.dumps(check.value)}"
                )
    return None


def evaluate(case: Case, output: str, tool_trace: list[dict[str, Any]] | None = None) -> list[str]:
    """Plain-sentence failures for one case; empty when every check passes. `tool_trace` is
    the tools the run (its last turn) called: [{name, ok, called, error, result_urls}]."""
    if len(output) > MAX_OUTPUT_CHARS:
        return ["The reply is too long to check (over 100,000 characters)."]
    trace = list(tool_trace or [])
    return [
        f
        for c in case.checks
        if (f := _tool_check(c, output, trace) if isinstance(c, TOOL_KINDS) else _check(c, output))
    ]
