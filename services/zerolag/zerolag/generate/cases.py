"""The test-case schema the model writes into tests/cases.yaml, and deterministic checks."""

import json
import re
import time
import unicodedata
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Literal

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from zerolag.builder.prd import ToolName
from zerolag.employees.plan import never_employee

if TYPE_CHECKING:
    from zerolag.builder.prd import TaskLimits, TaskPlan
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


class CitesDocument(_Strict):
    """The reply cites a passage that knowledge_search returned in the same run: the
    document's title as a whole phrase, and (with `page`, which the build sets from the plan's
    mustCite) that passage's page or unit label next to it."""

    kind: Literal["cites_document"]
    page: bool = True


class Judge(_Strict):
    """A small model grades the reply against `rubric` (Zerolag's runner scores it; only saved
    test sets may hold one, and `evaluate` skips it)."""

    kind: Literal["judge"]
    rubric: Annotated[str, Field(min_length=1, max_length=300)]


NO_JUDGE = "judge checks are only for saved test sets."
TOOL_KINDS = (UsedTool, DidNotUseTool, CitesUrl, MaxToolCalls, CitesDocument)
KNOWLEDGE_TOOL = "knowledge_search"
NEEDS_DOCUMENTS = "Add documents in the Setup tab to run this check."


def is_knowledge_case(case: "Case | TaskCase") -> bool:
    """A case that needs the agent's documents: it checks a citation or knowledge_search use."""
    return any(
        isinstance(c, CitesDocument) or (isinstance(c, UsedTool) and c.tool == KNOWLEDGE_TOOL)
        for c in case.checks
    )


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
    | MaxToolCalls
    | CitesDocument
    | Judge,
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


# ---- test cases for `task` (long-running) agents

# Per-case caps, so a task build's test spend stays at about $1.
CASE_MAX_MINUTES = 10
CASE_MAX_TOOL_CALLS = 40
CASE_MAX_COST_USD = 0.50
MAX_TASK_CASES = 5
MIN_BATCH_ITEMS = 2
MAX_BATCH_ITEMS = 5
MAX_AFTER_EVENTS = 100
NO_KILL_CASE = "A long-running agent's tests need one case that restarts it (kill_after_events)."


class ResearchTask(_Strict):
    input: Annotated[str, Field(min_length=1)]


class BatchTask(_Strict):
    items: list[Any]
    instruction: Annotated[str, Field(min_length=1)] | None = None


class CaseLimits(_Strict):
    """A case's limits; each may only lower the plan's (checked in parse_cases)."""

    time_minutes: Annotated[int, Field(ge=1)] | None = None
    tool_calls: Annotated[int, Field(ge=1)] | None = None
    cost_usd: Annotated[float, Field(gt=0)] | None = None


class TaskCase(_Strict):
    example: Annotated[int, Field(ge=0)]
    task: ResearchTask | BatchTask
    limits: CaseLimits | None = None
    expect: Literal["succeeded", "stopped", "cancelled"]
    kill_after_events: Annotated[int, Field(ge=1, le=MAX_AFTER_EVENTS)] | None = None
    cancel_after_events: Annotated[int, Field(ge=1, le=MAX_AFTER_EVENTS)] | None = None
    checks: Annotated[list[Check], Field(max_length=MAX_CHECKS)] = Field(default_factory=list)


def _vet_task_case(i: int, case: TaskCase, task: "TaskPlan | None") -> None:
    if case.kill_after_events is not None and case.cancel_after_events is not None:
        raise ValueError(f"Test case {i} can restart the agent or cancel the task, not both.")
    if case.cancel_after_events is not None and case.expect != "cancelled":
        raise ValueError(f"Test case {i} cancels the task, so it must expect cancelled.")
    if case.expect == "cancelled" and case.cancel_after_events is None:
        raise ValueError(f"Test case {i} expects cancelled but never cancels the task.")
    if case.expect == "cancelled" and case.checks:
        raise ValueError(
            f"Test case {i} expects cancelled, and a cancelled case has no result to check."
        )
    # the plan's shape was checked before validation (_vet_task_shape)
    if isinstance(case.task, BatchTask) and not (
        MIN_BATCH_ITEMS <= len(case.task.items) <= MAX_BATCH_ITEMS
    ):
        raise ValueError(f"Test case {i} needs {MIN_BATCH_ITEMS} to {MAX_BATCH_ITEMS} items.")
    limits = case.limits
    if limits is None:
        return
    if limits.time_minutes is not None and limits.time_minutes > CASE_MAX_MINUTES:
        raise ValueError(
            f"Test case {i} allows {limits.time_minutes} minutes; a test case can run at "
            f"most {CASE_MAX_MINUTES}."
        )
    if limits.tool_calls is not None and limits.tool_calls > CASE_MAX_TOOL_CALLS:
        raise ValueError(
            f"Test case {i} allows {limits.tool_calls} tool calls; a test case can use at "
            f"most {CASE_MAX_TOOL_CALLS}."
        )
    if limits.cost_usd is not None and limits.cost_usd > CASE_MAX_COST_USD:
        raise ValueError(
            f"Test case {i} allows ${limits.cost_usd:.2f}; a test case can spend at most "
            f"${CASE_MAX_COST_USD:.2f}."
        )
    if task is None:
        return
    plan = task.limits
    for given, cap, words, shown in (
        (limits.time_minutes, plan.time_minutes, "time", f"{plan.time_minutes} minutes"),
        (limits.tool_calls, plan.tool_calls, "tool calls", str(plan.tool_calls)),
        (limits.cost_usd, plan.cost_usd, "spend", f"${plan.cost_usd:.2f}"),
    ):
        if given is not None and given > cap:
            raise ValueError(f"Test case {i} allows more {words} than the plan ({shown}).")


def _vet_task_shape(i: int, item: Any, plan: "TaskPlan") -> None:
    """Check a case's `task` against the one shape the plan has, so a malformed case gets
    that shape's error rather than every shape's."""
    start = item.get("task") if isinstance(item, dict) else None
    if not isinstance(start, dict):
        return  # TaskCase reports a missing or non-mapping task
    if plan.shape == "research" and "items" in start:
        raise ValueError(f"Test case {i} sends a list of items, but this agent does research.")
    if plan.shape == "batch" and "input" in start:
        raise ValueError(f"Test case {i} sends a question, but this agent works on lists of items.")
    model = BatchTask if plan.shape == "batch" else ResearchTask
    try:
        model.model_validate(start)
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in ("task", *first["loc"]))
        raise ValueError(f"Test case {i} is invalid at '{where}': {first['msg']}") from None


def effective_limits(case: TaskCase, plan: "TaskPlan") -> "TaskLimits":
    """The limits a case's task runs with: each the lowest of the case's (when given), the
    plan's and the per-case cap, so a test never runs on the plan's full limits."""
    from zerolag.builder.prd import TaskLimits

    given = case.limits or CaseLimits()

    def low(value: Any, plan_value: Any, cap: Any) -> Any:
        return min(v for v in (value, plan_value, cap) if v is not None)

    return TaskLimits(
        time_minutes=low(given.time_minutes, plan.limits.time_minutes, CASE_MAX_MINUTES),
        tool_calls=low(given.tool_calls, plan.limits.tool_calls, CASE_MAX_TOOL_CALLS),
        cost_usd=low(given.cost_usd, plan.limits.cost_usd, CASE_MAX_COST_USD),
    )


def _parse_task_cases(
    data: list[Any], tools: Sequence[str], task: "TaskPlan | None"
) -> list[TaskCase]:
    if len(data) > MAX_TASK_CASES:
        raise ValueError(f"A long-running agent has at most {MAX_TASK_CASES} test cases.")
    cases: list[TaskCase] = []
    for i, item in enumerate(data, 1):
        if task is not None:
            _vet_task_shape(i, item, task)
        try:
            cases.append(TaskCase.model_validate(item))
        except ValidationError as e:
            raise ValueError(_invalid(i, e)) from None
        _vet_task_case(i, cases[-1], task)
        _vet_tool_checks(i, cases[-1], tools)
        if any(isinstance(c, CitesDocument) for c in cases[-1].checks):
            raise ValueError(
                f"Test case {i} checks a document citation, which a long-running agent's tests "
                "can't check yet. Use used_tool knowledge_search instead."
            )
    if not any(c.kill_after_events is not None for c in cases):
        raise ValueError(NO_KILL_CASE)
    return cases


def _invalid(i: int, e: ValidationError) -> str:
    first = e.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    return f"Test case {i} is invalid at '{where}': {first['msg']}"


def parse_cases(
    text: str,
    tools: Sequence[str] = (),
    template: str | None = None,
    task: "TaskPlan | None" = None,
    allow_judge: bool = False,
) -> list[Any]:
    """Parse a cases.yaml for an agent with `tools`; raises ValueError with a plain
    message. Tool-trace checks need tools, and `used_tool` one the agent has. A `task`
    template's file holds TaskCase objects (its plan settings `task` check shape and
    limits); every other template's holds Case objects. `judge` checks are refused unless
    `allow_judge` (saved test sets)."""
    if template is not None:
        never_employee(template)
    if len(text.encode()) > MAX_CASES_BYTES:
        raise ValueError("tests/cases.yaml is too large (over 64 KB)")
    try:
        data = yaml.load(text, Loader=_NoAliasLoader)
    except yaml.YAMLError:
        raise ValueError("tests/cases.yaml is not valid YAML") from None
    if not isinstance(data, list) or not data:
        raise ValueError("tests/cases.yaml must be a list of test cases")
    if template == "task":
        parsed = _parse_task_cases(data, tools, task)
        _vet_judge(parsed, allow_judge)
        return parsed
    cases: list[Case] = []
    for i, item in enumerate(data, 1):
        try:
            cases.append(Case.model_validate(item))
        except ValidationError as e:
            raise ValueError(_invalid(i, e)) from None
        _vet_tool_checks(i, cases[-1], tools)
    _vet_judge(cases, allow_judge)
    return cases


def _vet_judge(cases: Sequence[Any], allow_judge: bool) -> None:
    if not allow_judge and any(isinstance(c, Judge) for case in cases for c in case.checks):
        raise ValueError(NO_JUDGE)


SOURCE_TOOLS = ("web_search", "read_page", "fetch_json")


def _vet_tool_checks(i: int, case: "Case | TaskCase", tools: Sequence[str]) -> None:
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
        if isinstance(check, CitesDocument) and KNOWLEDGE_TOOL not in tools:
            raise ValueError(
                f"Test case {i} checks that the reply cites a document, but this agent doesn't "
                "search documents (knowledge_search)."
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


def _trace_passages(trace: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The passages knowledge_search returned: [{document, page, unit}] (see runner.KnowledgeTap)."""
    return [
        p
        for call in trace
        for p in call.get("result_documents") or ()
        if isinstance(p, dict) and isinstance(p.get("document"), str) and p["document"].strip()
    ]


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _phrase(text: str) -> str:
    """`text` as a whole-phrase pattern: word boundaries at both ends, any run of spaces."""
    words = [re.escape(w) for w in text.split()]
    return r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)"


def _titles(title: str) -> list[str]:
    """A document title as a reply may name it: as given, and without a file extension."""
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", title).strip()
    return [n for n in dict.fromkeys((title.strip(), stem)) if len(n) >= 3]


# A title counts as cited (when no page is needed, or the passage has none) only in a
# citation's shape: in brackets or quotes, or after "source" / "see" / "according to".
_CITE_BEFORE = re.compile(r"(?:[(\[\"'“‘*_]|source[s]?\s*:|(?<!\w)see|according\s+to)\s*$")
_WINDOW = 80  # characters before or after the title where its page or unit must appear


def _marker(passage: dict[str, Any]) -> str | None:
    """The pattern for the passage's page ("p. 4", "page 4", "pp. 4") or unit label."""
    parts = []
    page = passage.get("page")
    if isinstance(page, int) and not isinstance(page, bool):
        parts.append(rf"(?<!\w)(?:p|pp|page|pg)\.?\s*{page}(?!\d)")
    unit = passage.get("unit")
    if isinstance(unit, str) and len(unit.strip()) >= 2:
        parts.append(_phrase(_norm(unit)))
    return "|".join(parts) or None


def _cites(text: str, passage: dict[str, Any], page: bool) -> bool:
    marker = _marker(passage) if page else None
    for title in _titles(passage["document"]):
        for m in re.finditer(_phrase(_norm(title)), text):
            if marker is not None:
                near = (
                    text[max(0, m.start() - _WINDOW) : m.start()]
                    + " "
                    + text[m.end() : m.end() + _WINDOW]
                )
                if re.search(marker, near):
                    return True
            elif _CITE_BEFORE.search(text[max(0, m.start() - 20) : m.start()]):
                return True
    return False


def cites_document(output: str, passages: Iterable[dict[str, Any]], page: bool = True) -> bool:
    """Whether `output` cites one of the passages knowledge_search returned: its document
    title as a whole phrase (case and Unicode form ignored), followed within a few words by
    that passage's page or unit when `page` and the passage has one; otherwise in a
    citation's shape (brackets, quotes, "source:")."""
    text = _norm(output)
    return any(_cites(text, p, page) for p in passages)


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
        case CitesDocument():
            if not cites_document(output, _trace_passages(trace), check.page):
                return "The reply doesn't cite a document it found."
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
    the tools the run (its last turn) called: [{name, ok, called, error, result_urls}], plus
    `result_documents` on knowledge_search calls (the passages it returned: document, page,
    unit)."""
    return _failures(case.checks, output, tool_trace)


def _failures(
    checks: Sequence[Check], output: str, tool_trace: list[dict[str, Any]] | None
) -> list[str]:
    if len(output) > MAX_OUTPUT_CHARS:
        return ["The reply is too long to check (over 100,000 characters)."]
    trace = list(tool_trace or [])
    return [
        f
        for c in checks
        if (f := _tool_check(c, output, trace) if isinstance(c, TOOL_KINDS) else _check(c, output))
    ]


def task_output(result: Any) -> str:
    """The text a task's checks read: a text result as is; a JSON result (a batch's
    {items, succeeded, failed, skipped, summary?}, or a research JSON report) as JSON."""
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)


def evaluate_task(
    case: TaskCase, task_json: dict[str, Any], tool_trace: list[dict[str, Any]] | None = None
) -> list[str]:
    """Plain-sentence failures for one task case, from the task as GET /v1/tasks/{id}
    returns it and the tools it called (shaped like runner.tool_trace)."""
    status = task_json.get("status")
    if status != case.expect:
        return [f"The task ended {status}, expected {case.expect}."]
    if not case.checks:
        return []
    result = task_json.get("result")
    if result is None:
        return ["The task has no result to check."]
    return _failures(case.checks, task_output(result), tool_trace)


# ---- the owner's criteria for the quality scorer (Level 8)


def _criterion(check: dict[str, Any]) -> str | None:
    kind = check.get("kind")
    sentences = {
        "contains": lambda c: f'The reply contains "{c.get("value")}".',
        "not_contains": lambda c: f'The reply doesn\'t contain "{c.get("value")}".',
        "regex": lambda c: f"The reply matches the pattern '{c.get('pattern')}'.",
        "max_words": lambda c: f"The reply has at most {c.get('value')} words.",
        "max_chars": lambda c: f"The reply has at most {c.get('value')} characters.",
        "used_tool": lambda c: f"The agent uses the tool {c.get('tool')}.",
        "did_not_use_tool": lambda c: f"The agent doesn't use the tool {c.get('tool')}.",
        "max_tool_calls": lambda c: f"The agent makes at most {c.get('n')} tool calls.",
        "judge": lambda c: str(c.get("rubric") or "").strip() or None,
        "json_schema_valid": lambda c: "The reply is JSON that matches the owner's schema.",
        "json_path_equals": lambda c: (
            f"The reply's JSON has {c.get('path')} equal to {json.dumps(c.get('value'))}."
        ),
        "cites_url": lambda c: "The reply cites a web address.",
        "cites_document": lambda c: "The reply cites a document.",
    }
    make = sentences.get(str(kind))
    return make(check) if make is not None else None


def owner_criteria(checks: Sequence[Any]) -> str | None:
    """A case's checks as plain sentences, one per line, for the quality scorer: the owner's
    own criteria for this input (a judge rubric as written). None when there are none."""
    lines = []
    for check in checks:
        raw = (
            check.model_dump(mode="json", by_alias=True) if hasattr(check, "model_dump") else check
        )
        if isinstance(raw, dict) and (line := _criterion(raw)):
            lines.append(line)
    return "\n".join(lines) or None
