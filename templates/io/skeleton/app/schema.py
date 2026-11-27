"""Checks a JSON reply against the output schema.

Only a small allowlist of keywords is accepted (`vet_schema`), so no `$schema`, `$ref`,
combinator or regex-bearing keyword other than `pattern` ever reaches the validator. The
validator (`SafeValidator`) knows only those keywords, runs `pattern` on the `regex` engine
(stdlib `re` has no timeout, so a pattern that backtracks badly could otherwise hang a run),
and is pinned so a subschema can never switch it to another validator class. Every pattern
is vetted (`vet_pattern`) before it is compiled, and one check shares a single time budget
across all its regex searches. Zerolag vets the schema the same way before it is written
into the PRD.
"""

import time
from contextvars import ContextVar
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
    token = _deadline.set(time.monotonic() + TIME_BUDGET)
    try:
        vet_schema(schema)
        error = best_match(SafeValidator(schema).iter_errors(value))
    except ValueError as e:
        return f"The output schema isn't a valid JSON Schema: {e}"
    except ValidationError as e:  # a pattern that couldn't be evaluated
        return f"The output schema isn't a valid JSON Schema: {e.message}"
    except PatternTimeout:
        return TIMED_OUT
    except RecursionError:
        return "The reply didn't match the output schema: it is nested too deeply."
    finally:
        _deadline.reset(token)
    if error is not None:
        return f"The reply didn't match the output schema: {error.message}"
    return None


MAX_SCHEMA_DEPTH = 10
MAX_SCHEMA_NODES = 500
MAX_PATTERN = 300
MAX_REPEAT = 100
MAX_REPEATS = 2
TIME_BUDGET = 2.0  # seconds for one whole check, shared by every regex search in it
REPEATS_SENTENCE = "The pattern repeats too much; keep repeat counts at 100 or less."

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
_COUNTED = regex.compile(r"\{\s*(\d*)\s*(?:,\s*(\d*)\s*)?\}")
_BRACED_ESCAPE = regex.compile(r"[A-Za-z]\{[^}]*\}")  # \x{41}, \p{L}, \N{SPACE}, ...


def vet_pattern(pattern: Any) -> None:
    """Raise ValueError unless `pattern` is a short regex with few, small counted repeats
    that compiles. Run before compiling ANY model- or PRD-supplied pattern: the regex engine
    can take unbounded time and memory just compiling `(?:a{4294967294}){4294967294}`."""
    if not isinstance(pattern, str):
        raise ValueError("A pattern must be a string.")  # noqa: TRY004 (pydantic)
    if len(pattern) > MAX_PATTERN:
        raise ValueError(f"A pattern can't be longer than {MAX_PATTERN} characters.")
    repeats, i = 0, 0
    while i < len(pattern):
        if pattern[i] == "\\":
            braced = _BRACED_ESCAPE.match(pattern, i + 1)
            i = braced.end() if braced else i + 2
            continue
        counted = _COUNTED.match(pattern, i) if pattern[i] == "{" else None
        if counted and (counted.group(1) or counted.group(2)):
            repeats += 1
            bounds = [int(b) for b in counted.groups() if b]
            if repeats > MAX_REPEATS or max(bounds) > MAX_REPEAT:
                raise ValueError(REPEATS_SENTENCE)
            i = counted.end()
            continue
        i += 1
    try:
        regex.compile(pattern)
    except regex.error:
        raise ValueError(f"The pattern '{pattern}' isn't a valid regular expression") from None


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def vet_schema(schema: Any) -> None:
    """Raise ValueError unless `schema` uses only the allowlisted keywords, with sane values,
    nested at most MAX_SCHEMA_DEPTH deep and at most MAX_SCHEMA_NODES schemas in all. The root
    and each value of `properties` and `items` are schemas; property names are free strings;
    nothing else is a schema."""
    _vet(schema, 1, [0])


def _vet(schema: Any, depth: int, seen: list[int]) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError(f"Schemas can't be nested more than {MAX_SCHEMA_DEPTH} levels deep.")
    seen[0] += 1
    if seen[0] > MAX_SCHEMA_NODES:
        raise ValueError(f"A schema can't contain more than {MAX_SCHEMA_NODES} schemas in all.")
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
                _vet(sub, depth + 1, seen)
        elif key == "items":
            _vet(value, depth + 1, seen)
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
            vet_pattern(value)
        elif key in ("description", "title") and not isinstance(value, str):
            raise ValueError(bad + "a string.")


def search(pattern: str, text: str, deadline: float) -> bool:
    """regex.search bounded by `deadline` (a time.monotonic() value). Raises TimeoutError
    once the deadline has passed, and ValueError for a pattern that fails `vet_pattern`."""
    vet_pattern(pattern)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return regex.search(pattern, text, timeout=remaining) is not None


_deadline: ContextVar[float | None] = ContextVar("schema_deadline", default=None)


def _search(pattern: str, text: str) -> bool:
    deadline = _deadline.get() or time.monotonic() + TIME_BUDGET
    try:
        return search(pattern, text, deadline)
    except TimeoutError:
        raise PatternTimeout from None
    except ValueError as e:
        raise ValidationError(str(e)) from None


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
