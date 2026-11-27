"""The test-case schema the model writes into tests/cases.yaml, and deterministic checks."""

import json
import re
from typing import Annotated, Any, Literal

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError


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
    pattern: Annotated[str, Field(min_length=1)]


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
    checks: Annotated[list[Check], Field(min_length=1)]


def parse_cases(text: str) -> list[Case]:
    """Parse a cases.yaml; raises ValueError with a plain message."""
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
                found = re.search(check.pattern, output)
            except re.error:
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
            if actual != check.value:
                return (
                    f"'{check.path}' in the reply is {json.dumps(actual)}; "
                    f"expected {json.dumps(check.value)}"
                )
    return None


def evaluate(case: Case, output: str) -> list[str]:
    """Plain-sentence failures for one case; empty when every check passes."""
    return [f for c in case.checks if (f := _check(c, output))]
