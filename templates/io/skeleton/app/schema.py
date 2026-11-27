"""Checks a JSON reply against the output schema.

Only a small allowlist of keywords is accepted (`vet_schema`), so no `$schema`, `$ref`,
combinator or regex-bearing keyword other than `pattern` ever reaches the validator. The
validator (`SafeValidator`) knows only those keywords, runs `pattern` on the `regex` engine
with a timeout (stdlib `re` has none, so a pattern that backtracks badly could otherwise hang
a run), and is pinned so a subschema can never switch it to another validator class.
Zerolag vets the schema the same way before it is written into the PRD.
"""

from typing import Any

import attrs
import regex
from jsonschema import Draft202012Validator, ValidationError, validators
from jsonschema.exceptions import best_match

TIMED_OUT = "The reply couldn't be checked against the output shape in time."


class PatternTimeout(Exception):
    pass


def check(value: Any, schema: dict[str, Any]) -> str | None:
    """None when `value` matches `schema`, else a plain sentence saying why not."""
    try:
        vet_schema(schema)
        error = best_match(SafeValidator(schema).iter_errors(value))
    except ValueError as e:
        return f"The output schema isn't a valid JSON Schema: {e}"
    except PatternTimeout:
        return TIMED_OUT
    except RecursionError:
        return "The reply didn't match the output schema: it is nested too deeply."
    if error is not None:
        return f"The reply didn't match the output schema: {error.message}"
    return None


MAX_SCHEMA_DEPTH = 10
MAX_PATTERN = 300
REGEX_TIMEOUT = 0.5

# The keywords Zerolag accepts in a JSON schema, in the order they are listed to the user.
ALLOWED_KEYWORDS: tuple[str, ...] = (
    "type",
    "properties",
    "required",
    "items",
    "enum",
    "const",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "additionalProperties",
    "pattern",
    "description",
    "title",
)
_TYPES = ("string", "number", "integer", "boolean", "object", "array", "null")
_NUMBERS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
_COUNTS = ("minLength", "maxLength", "minItems", "maxItems")


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def vet_schema(schema: Any, depth: int = 1) -> None:
    """Raise ValueError unless `schema` uses only the allowlisted keywords, with sane values,
    nested at most MAX_SCHEMA_DEPTH deep. The root and each value of `properties` and `items`
    are schemas; property names are free strings; nothing else is a schema."""
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError(f"Schemas can't be nested more than {MAX_SCHEMA_DEPTH} levels deep.")
    if not isinstance(schema, dict):
        raise ValueError("Each schema must be a JSON object.")  # noqa: TRY004 (pydantic)
    for key, value in schema.items():
        if key not in ALLOWED_KEYWORDS:
            raise ValueError(
                f"The schema uses '{key}', which Zerolag doesn't support. "
                f"Use: {', '.join(ALLOWED_KEYWORDS)}."
            )
        bad = f"The schema's '{key}' must be "
        if key == "type":
            names = value if isinstance(value, list) else [value]
            if not names or any(n not in _TYPES for n in names) or len(set(names)) != len(names):
                raise ValueError(bad + f"one of {', '.join(_TYPES)}, or a list of them.")
        elif key == "properties":
            if not isinstance(value, dict):
                raise ValueError(bad + "an object mapping names to schemas.")
            for sub in value.values():
                vet_schema(sub, depth + 1)
        elif key == "items":
            vet_schema(value, depth + 1)
        elif key == "required":
            if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
                raise ValueError(bad + "a list of property names.")
        elif key == "enum":
            if not isinstance(value, list) or not value:
                raise ValueError(bad + "a non-empty list.")
        elif key in _NUMBERS:
            if not _number(value):
                raise ValueError(bad + "a number.")
        elif key in _COUNTS:
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(bad + "a whole number, 0 or more.")
        elif key == "additionalProperties":
            if not isinstance(value, bool):
                raise ValueError(bad + "true or false.")
        elif key == "pattern":
            if not isinstance(value, str):
                raise ValueError(bad + "a string.")
            if len(value) > MAX_PATTERN:
                raise ValueError(f"A schema pattern can't be longer than {MAX_PATTERN} characters.")
            try:
                regex.compile(value)
            except regex.error:
                raise ValueError(
                    f"The schema pattern '{value}' isn't a valid regular expression"
                ) from None
        elif key in ("description", "title") and not isinstance(value, str):
            raise ValueError(bad + "a string.")


def _search(pattern: str, text: str) -> bool:
    if len(pattern) > MAX_PATTERN:
        raise ValidationError(f"A schema pattern can't be longer than {MAX_PATTERN} characters.")
    try:
        return regex.search(pattern, text, timeout=REGEX_TIMEOUT) is not None
    except TimeoutError:
        raise PatternTimeout from None
    except regex.error:
        raise ValidationError(f"The schema pattern '{pattern}' isn't a valid regular expression")


def _pattern(validator: Any, patrn: str, instance: Any, schema: Any) -> Any:
    if validator.is_type(instance, "string") and not _search(patrn, instance):
        yield ValidationError(f"{instance!r} does not match {patrn!r}")


def _additional_properties(validator: Any, ap: Any, instance: Any, schema: Any) -> Any:
    if ap is False and validator.is_type(instance, "object"):
        extras = sorted(k for k in instance if k not in schema.get("properties", {}))
        if extras:
            joined = ", ".join(repr(k) for k in extras)
            verb = "was" if len(extras) == 1 else "were"
            yield ValidationError(
                f"Additional properties are not allowed ({joined} {verb} unexpected)"
            )


_STOCK = Draft202012Validator.VALIDATORS
_KEYWORDS = {k: _STOCK[k] for k in ALLOWED_KEYWORDS if k in _STOCK} | {
    "pattern": _pattern,
    "additionalProperties": _additional_properties,
}

SafeValidator: Any = validators.create(
    meta_schema=Draft202012Validator.META_SCHEMA,
    validators=_KEYWORDS,
    type_checker=Draft202012Validator.TYPE_CHECKER,
)


def _pinned_evolve(self: Any, **changes: Any) -> Any:
    """jsonschema's evolve, minus the `$schema` lookup: always the same validator class."""
    cls = type(self)
    changes.setdefault("schema", self.schema)
    for field in attrs.fields(cls):
        if field.init and field.alias not in changes:
            changes[field.alias] = getattr(self, field.name)
    return cls(**changes)


SafeValidator.evolve = _pinned_evolve
