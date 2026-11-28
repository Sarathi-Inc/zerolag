"""Tool registry and the shared types every tool uses."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import jsonschema

from zerolag.tools import calc, clock


class ToolInputError(Exception):
    """Bad input; the message is a plain sentence."""


@dataclass
class ToolResult:
    ok: bool
    result: dict | None = None
    error: str | None = None
    provider: str | None = None
    cost_usd: Decimal = Decimal(0)


@dataclass
class ToolContext:
    http: Callable[..., Any] | None = None  # httpx client factory
    settings: Any = None
    resolver: Callable[..., Any] | None = None  # DNS lookup, injectable
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    input_schema: dict
    run: Callable[[dict, ToolContext], Awaitable[ToolResult]]
    timeout_s: float = 20


REGISTRY: dict[str, ToolDef] = {}


def register(tool: ToolDef) -> None:
    REGISTRY[tool.name] = tool


def validate_input(tool: ToolDef, data: dict) -> dict:
    """Check data against the tool's schema; return it with defaults filled in."""
    if not isinstance(data, dict):
        raise ToolInputError("The input must be a JSON object.")
    error = jsonschema.Draft202012Validator(tool.input_schema).iter_errors(data)
    first = next(iter(sorted(error, key=lambda e: list(e.path))), None)
    if first:
        where = ".".join(str(p) for p in first.path)
        msg = first.message.rstrip(".")
        raise ToolInputError(f"{where}: {msg}." if where else f"{msg}.")
    out = dict(data)
    for key, spec in tool.input_schema.get("properties", {}).items():
        if key not in out and "default" in spec:
            out[key] = spec["default"]
    return out


async def _not_built(data: dict, ctx: ToolContext) -> ToolResult:
    raise NotImplementedError


async def _calculator(data: dict, ctx: ToolContext) -> ToolResult:
    try:
        return ToolResult(ok=True, result={"result": calc.evaluate(data["expression"])})
    except calc.CalcError as e:
        return ToolResult(ok=False, error=str(e))


async def _datetime_now(data: dict, ctx: ToolContext) -> ToolResult:
    try:
        return ToolResult(ok=True, result=clock.datetime_now(data, now=ctx.now))
    except clock.ClockError as e:
        return ToolResult(ok=False, error=str(e))


_URL = {"type": "string", "minLength": 1, "maxLength": 2000}
_IANA = {"type": "string", "minLength": 1, "maxLength": 64}

for _tool in [
    ToolDef(
        "web_search",
        "Search the web. Returns titles, URLs and snippets.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 400},
                "num_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        _not_built,
    ),
    ToolDef(
        "read_page",
        "Fetch a public web page and return its readable text.",
        {"type": "object", "properties": {"url": _URL}, "required": ["url"], "additionalProperties": False},
        _not_built,
    ),
    ToolDef(
        "fetch_json",
        "GET a public JSON API and return the parsed response.",
        {
            "type": "object",
            "properties": {
                "url": _URL,
                "query": {
                    "type": "object",
                    "additionalProperties": {"type": ["string", "integer", "number", "boolean"]},
                },
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        _not_built,
    ),
    ToolDef(
        "calculator",
        "Evaluate an arithmetic expression (+ - * / // % **, parentheses, pi, e, "
        "sqrt abs round min max floor ceil).",
        {
            "type": "object",
            "properties": {"expression": {"type": "string", "minLength": 1, "maxLength": 200}},
            "required": ["expression"],
            "additionalProperties": False,
        },
        _calculator,
    ),
    ToolDef(
        "datetime_now",
        "Get the current date and time in a time zone, or convert a time between zones.",
        {
            "type": "object",
            "properties": {
                "timezone": _IANA,
                "convert": {
                    "type": "object",
                    "properties": {
                        "time": {"type": "string", "minLength": 1, "maxLength": 64},
                        "from": _IANA,
                        "to": _IANA,
                    },
                    "required": ["time", "from", "to"],
                    "additionalProperties": False,
                },
            },
            "additionalProperties": False,
        },
        _datetime_now,
    ),
]:
    register(_tool)
