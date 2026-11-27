"""Bounded JSON Schema handling for model-written schemas: depth and pattern-length caps, and
a validator whose regex keywords run on the `regex` engine with a timeout (stdlib `re` has
none, so a crafted `pattern` could hang a build)."""

from typing import Any

import regex
from jsonschema import Draft202012Validator, ValidationError, validators

MAX_SCHEMA_DEPTH = 10
MAX_PATTERN = 300
REGEX_TIMEOUT = 0.5
TIMEOUT_SENTENCE = "The check's pattern took too long to evaluate."


def vet_schema(node: Any, depth: int = 1) -> None:
    """Raise ValueError when a schema nests deeper than the cap or carries a long regex."""
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError("Schemas can't be nested more than 10 levels deep.")
    if isinstance(node, dict):
        for key, value in node.items():
            too_long = (
                isinstance(value, str) and key == "pattern" and len(value) > MAX_PATTERN
            ) or (
                key == "patternProperties"
                and isinstance(value, dict)
                and any(len(str(p)) > MAX_PATTERN for p in value)
            )
            if too_long:
                raise ValueError(f"A schema pattern can't be longer than {MAX_PATTERN} characters.")
            vet_schema(value, depth + 1)
    elif isinstance(node, list):
        for item in node:
            vet_schema(item, depth + 1)


def _search(pattern: str, text: str) -> bool:
    if len(pattern) > MAX_PATTERN:
        raise ValidationError(f"A schema pattern can't be longer than {MAX_PATTERN} characters.")
    try:
        return regex.search(pattern, text, timeout=REGEX_TIMEOUT) is not None
    except TimeoutError:
        raise ValidationError(TIMEOUT_SENTENCE) from None
    except regex.error:
        raise ValidationError(f"The schema pattern '{pattern}' isn't a valid regular expression")


def _pattern(validator: Any, patrn: str, instance: Any, schema: Any) -> Any:
    if validator.is_type(instance, "string") and not _search(patrn, instance):
        yield ValidationError(f"{instance!r} does not match {patrn!r}")


def _pattern_properties(validator: Any, props: dict[str, Any], instance: Any, schema: Any) -> Any:
    if not validator.is_type(instance, "object"):
        return
    for pattern, subschema in props.items():
        for k, v in instance.items():
            if _search(pattern, k):
                yield from validator.descend(v, subschema, path=k, schema_path=pattern)


SafeValidator = validators.extend(
    Draft202012Validator, {"pattern": _pattern, "patternProperties": _pattern_properties}
)
