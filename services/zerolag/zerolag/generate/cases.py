"""The test-case schema the model writes into tests/cases.yaml, and deterministic checks."""

import json
import re
from typing import Annotated, Any, Literal

import jsonschema
import regex
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MAX_OUTPUT_CHARS = 100_000
MAX_CASES_BYTES = 64 * 1024
MAX_CHECKS = 10
MAX_PATTERN = 300
MAX_SCHEMA_DEPTH = 10
REGEX_TIMEOUT = 0.5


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


class MaxWords(_Strict):
    kind: Literal["max_words"]
    value: Annotated[int, Field(ge=1)]


class MaxChars(_Strict):
    kind: Literal["max_chars"]
    value: Annotated[int, Field(ge=1)]


def _vet_schema(node: Any, depth: int = 1, in_names: bool = False) -> None:
    """Model-written schemas can't carry regexes (they could hang the build) or nest deeply."""
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError("Schemas can't be nested more than 10 levels deep.")
    if isinstance(node, dict):
        for key, value in node.items():
            if not in_names and key in ("pattern", "patternProperties"):
                raise ValueError("Schemas can't use 'pattern'; use a regex check instead.")
            _vet_schema(value, depth + 1, in_names=key in ("properties", "$defs", "definitions"))
    elif isinstance(node, list):
        for item in node:
            _vet_schema(item, depth + 1)


class JsonSchemaValid(_Strict):
    kind: Literal["json_schema_valid"]
    schema_: dict[str, Any] = Field(alias="schema")

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("schema_")
    @classmethod
    def _safe_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        _vet_schema(schema)
        return schema


class JsonPathEquals(_Strict):
    kind: Literal["json_path_equals"]
    path: Annotated[str, Field(min_length=1)]
    value: Any


Check = Annotated[
    Contains | NotContains | Regex | MaxWords | MaxChars | JsonSchemaValid | JsonPathEquals,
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


def parse_cases(text: str) -> list[Case]:
    """Parse a cases.yaml; raises ValueError with a plain message."""
    if len(text.encode()) > MAX_CASES_BYTES:
        raise ValueError("tests/cases.yaml is too large (over 64 KB)")
    try:
        data = yaml.safe_load(text)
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
    return cases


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
    return json.loads(fenced.group(1) if fenced else text)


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
                found = regex.search(check.pattern, output, timeout=REGEX_TIMEOUT)
            except TimeoutError:
                return "The check's pattern took too long to evaluate."
            except regex.error:
                return f"The pattern '{check.pattern}' isn't a valid regular expression"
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
                jsonschema.validate(data, check.schema_)
            except jsonschema.ValidationError as e:
                where = ".".join(str(p) for p in e.absolute_path)
                at = f" at '{where}'" if where else ""
                return f"The reply's JSON doesn't match the expected shape{at}: {e.message}"
            except jsonschema.SchemaError:
                return "The expected JSON shape in this test is not a valid JSON Schema"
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


def evaluate(case: Case, output: str) -> list[str]:
    """Plain-sentence failures for one case; empty when every check passes."""
    if len(output) > MAX_OUTPUT_CHARS:
        return ["The reply is too long to check (over 100,000 characters)."]
    return [f for c in case.checks if (f := _check(c, output))]
