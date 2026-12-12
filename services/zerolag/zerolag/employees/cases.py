"""An AI employee's test cases: a request (with the chat before it, or a routine's run), the
app results recorded from the real job it came from, and the checks its answer must pass.

A case replays (`employees/replay.py`): every tool the model calls gets one of the recorded
results or a stand-in, so a test never sends email or changes real data."""

import json
from typing import Annotated, Any

from pydantic import Field, ValidationError, model_validator

from zerolag.assistant.tools import ASK_PERSON, FINAL_ANSWER, PROGRESS, SHARE_PLAN
from zerolag.generate.cases import (
    MAX_CHECKS,
    Contains,
    DidNotUseTool,
    Judge,
    MaxChars,
    MaxToolCalls,
    MaxWords,
    Message,
    NotContains,
    Regex,
    UsedTool,
    _Strict,
)

MAX_INPUT_CHARS = 20_000
MAX_HISTORY = 20
MAX_ROUTINE_CHARS = 80
MAX_RECORDED = 40
MAX_RESULT_CHARS = 20_000  # one recorded result, as JSON
MAX_RECORDED_CHARS = 200_000  # every recorded call (tool, input and result), as JSON
BOOKKEEPING = (SHARE_PLAN, PROGRESS, ASK_PERSON, FINAL_ANSWER)
ALLOWED_KINDS = (
    "contains",
    "not_contains",
    "regex",
    "max_words",
    "max_chars",
    "used_tool",
    "did_not_use_tool",
    "max_tool_calls",
    "judge",
)
REFUSED_KIND = "That check can't be used in an AI employee's test."
TOO_BIG_RESULT = "A recorded app result is too long."
TOO_MUCH_RECORDED = "The recorded app results are too long."
BAD_HISTORY = (
    "The conversation before the input must alternate and end with the AI employee's reply."
)
ToolNameAny = Annotated[str, Field(min_length=1, max_length=64)]  # as `Recorded.tool`


class AnyUsedTool(UsedTool):
    """`used_tool` naming any tool: an employee's tools aren't the builder's list."""

    tool: ToolNameAny  # type: ignore[assignment]


class AnyDidNotUseTool(DidNotUseTool):
    tool: ToolNameAny  # type: ignore[assignment]


EmployeeCheck = Annotated[
    Contains
    | NotContains
    | Regex
    | MaxWords
    | MaxChars
    | AnyUsedTool
    | AnyDidNotUseTool
    | MaxToolCalls
    | Judge,
    Field(discriminator="kind"),
]


def _json_len(data: Any) -> int:
    return len(json.dumps(data, ensure_ascii=False, default=str))


def _is_cut(result: dict) -> bool:
    return (
        set(result) == {"cut", "text"}
        and result["cut"] is True
        and isinstance(result["text"], str)
        and len(result["text"]) <= MAX_RESULT_CHARS
    )


class Recorded(_Strict):
    tool: Annotated[str, Field(min_length=1, max_length=64)]
    input: dict
    result: dict

    @model_validator(mode="after")
    def _small(self) -> "Recorded":
        if _json_len(self.result) > MAX_RESULT_CHARS and not _is_cut(self.result):
            raise ValueError(TOO_BIG_RESULT)
        return self


class EmployeeCase(_Strict):
    input: Annotated[str, Field(min_length=1, max_length=MAX_INPUT_CHARS)]
    history: Annotated[list[Message], Field(max_length=MAX_HISTORY)] = Field(default_factory=list)
    # set: the case replays a run of this routine (the prompt says nobody is watching)
    routine: Annotated[str, Field(min_length=1, max_length=MAX_ROUTINE_CHARS)] | None = None
    recorded: Annotated[list[Recorded], Field(max_length=MAX_RECORDED)] = Field(
        default_factory=list
    )
    checks: Annotated[list[EmployeeCheck], Field(min_length=1, max_length=MAX_CHECKS)]

    @model_validator(mode="after")
    def _shape(self) -> "EmployeeCase":
        if any(c.kind not in ALLOWED_KINDS for c in self.checks):
            raise ValueError(REFUSED_KIND)
        # history + input must be a valid conversation: user first, alternating, and the
        # employee's reply last (the input is the next user turn)
        roles = [m.role for m in self.history]
        if roles and (
            roles[-1] != "assistant"
            or any(r != ("user" if i % 2 == 0 else "assistant") for i, r in enumerate(roles))
        ):
            raise ValueError(BAD_HISTORY)
        if sum(_json_len(r.model_dump(mode="json")) for r in self.recorded) > MAX_RECORDED_CHARS:
            raise ValueError(TOO_MUCH_RECORDED)
        return self


def _sentence(e: ValidationError) -> str:
    first = e.errors()[0]
    ctx_error = (first.get("ctx") or {}).get("error")
    if isinstance(ctx_error, ValueError) and str(ctx_error).endswith("."):
        return str(ctx_error)  # one of this module's own sentences
    where = ".".join(str(p) for p in first["loc"])
    return f"This test case is invalid at '{where}': {first['msg']}."


def validate_employee_case(raw: dict) -> dict:
    """The plain dict of one valid case; ValueError with a sentence."""
    if not isinstance(raw, dict):
        raise ValueError("A test case must be an object.")  # noqa: TRY004 - callers catch ValueError
    checks = raw.get("checks")
    if isinstance(checks, list) and any(
        isinstance(c, dict) and c.get("kind") not in ALLOWED_KINDS for c in checks
    ):  # before the check's own validation, so the sentence is about the kind
        raise ValueError(REFUSED_KIND)
    try:
        case = EmployeeCase.model_validate(raw)
    except ValidationError as e:
        raise ValueError(_sentence(e)) from None
    return case.model_dump(mode="json", by_alias=True)


def record_steps(steps: list[tuple[str, dict, dict]]) -> list[dict]:
    """A job's tool calls ((name, input, result), in order) as a case's recordings: the
    bookkeeping tools dropped, each result over MAX_RESULT_CHARS cut to the start of its JSON,
    and no more added once the total would pass MAX_RECORDED_CHARS or MAX_RECORDED calls."""
    out: list[dict] = []
    total = 0
    for name, data, result in steps:
        if name in BOOKKEEPING or not 1 <= len(name) <= 64:  # a made-up name can't replay
            continue
        if len(out) >= MAX_RECORDED:
            break
        shown = json.dumps(result, ensure_ascii=False, default=str)
        if len(shown) > MAX_RESULT_CHARS:
            result = {"cut": True, "text": shown[:MAX_RESULT_CHARS]}
        record = {"tool": name, "input": data, "result": result}
        size = _json_len(record)
        if total + size > MAX_RECORDED_CHARS:
            break
        out.append(record)
        total += size
    return out
