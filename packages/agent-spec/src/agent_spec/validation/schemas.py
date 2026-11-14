"""Walk JSON Schemas along reference paths (ADR 0004, *Types*).

Only the common subset of JSON Schema is understood: `type`, `properties`,
`required`, `additionalProperties`, `items`, `minItems`, `maxItems` and `enum`.
Anything else (`$ref`, `anyOf`, ...) makes the result *unknown*, which the
checkers treat as "any type" rather than as an error.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..refs import Index, Name, Segment

Schema = dict[str, Any]
ANY: Schema = {}

ERROR_SCHEMA: Schema = {
    "type": "object",
    "required": ["code", "message", "retryable", "attempts"],
    "properties": {
        "code": {"type": "string"},
        "message": {"type": "string"},
        "retryable": {"type": "boolean"},
        "attempts": {"type": "integer"},
    },
    "additionalProperties": False,
}

APPROVAL_OUTPUT_SCHEMA: Schema = {
    "type": "object",
    "required": ["decision", "approver"],
    "properties": {
        "decision": {"type": "string", "enum": ["approved", "rejected"]},
        "approver": {"type": "string"},
    },
    "additionalProperties": False,
}


@dataclass(frozen=True, slots=True)
class Resolved:
    """The schema at the end of a path, and where it may be absent or null.

    `absent_after` / `null_after` are the number of path segments a guard must
    cover: a `has(...)` guard for absence, a `!= null` guard for null. Zero
    means the value is always present / never null.
    """

    schema: Schema
    absent_after: int = 0
    null_after: int = 0


class PathError(ValueError):
    pass


def json_types(schema: Schema) -> set[str] | None:
    """The JSON types a schema allows, or None if unknown."""
    if "enum" in schema and "type" not in schema:
        return {_json_type_of(v) for v in schema["enum"]}
    t = schema.get("type")
    if t is None:
        return None
    return {t} if isinstance(t, str) else set(t)


def _json_type_of(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _nullable(schema: Schema) -> bool:
    types = json_types(schema)
    return types is not None and "null" in types and len(types) > 1


def walk(schema: Schema, segments: tuple[Segment, ...], start: Resolved | None = None) -> Resolved:
    """Follow `segments` through `schema`. Raises PathError for impossible paths."""
    current = start or Resolved(schema)
    for i, seg in enumerate(segments, start=1):
        s = current.schema
        types = json_types(s)
        absent, null = current.absent_after, current.null_after
        if types is None:
            return Resolved(ANY, absent, null)
        if isinstance(seg, Index):
            if "array" not in types:
                raise PathError(f"cannot index [{seg.value}] into a non-array value")
            child = s.get("items", ANY)
            if not isinstance(child, dict):
                return Resolved(ANY, i, null)
            if s.get("minItems", 0) <= seg.value:
                absent = i
        else:
            name = seg.name if isinstance(seg, Name) else seg.value
            if "object" not in types:
                raise PathError(f"'{name}' is not available: the value is not an object")
            props = s.get("properties", {})
            if name in props:
                child = props[name]
                if name not in s.get("required", []):
                    absent = i
            else:
                extra = s.get("additionalProperties", True)
                if extra is False:
                    raise PathError(f"'{name}' is not a declared property")
                child = extra if isinstance(extra, dict) else ANY
                if name not in s.get("required", []):
                    absent = i
        if _nullable(child):
            null = i
        current = Resolved(child, absent, null)
    return current


def object_schema(properties: dict[str, Schema], required: list[str] | None = None) -> Schema:
    return {
        "type": "object",
        "properties": properties,
        "required": sorted(properties) if required is None else required,
        "additionalProperties": False,
    }


def compatible(source: Schema, target: Schema) -> bool:
    """Whether a value of `source` type may fill a field of `target` type."""
    src, dst = json_types(source), json_types(target)
    if src is None or dst is None:
        return True
    if "integer" in src and "number" in dst:
        src = (src - {"integer"}) | {"number"}
    return src <= dst
