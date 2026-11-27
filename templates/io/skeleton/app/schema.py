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
    except PatternTooSlow:  # the engine ran out of memory or stack compiling a pattern
        return TIMED_OUT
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
# ---- pattern whitelist (kept identical in templates/io/skeleton/app/schema.py) ----
# A pattern is parsed against a small whitelist before the regex engine ever sees it, so
# nothing outside plain text, classes, groups and small repeats can reach `regex.compile`.

MAX_GROUP_DEPTH = 5
UNSUPPORTED_SENTENCE = (
    "The pattern uses something Zerolag doesn't support. "
    "Use plain text, character classes, groups and simple repeats."
)
REPEATS_SENTENCE = "The pattern repeats too much; keep repeat counts at 100 or less."
PATTERN_SYNTAX = (
    "A pattern (in a regex check or a schema) may use only: plain characters; a backslash before a symbol (\\. \\( \\$ \\- "
    "...); \\d \\D \\w \\W \\s \\S \\b \\B \\n \\t; character classes like [A-Za-z0-9_] or "
    "[^,]; . ^ $ and |; groups (...) and (?:...) nested at most 5 deep; repeats ? * + {n} "
    "{n,} {n,m} with n and m at most 100 and at most 2 counted repeats per pattern; and "
    "(?i) at the very start for case-insensitive. No lookarounds, backreferences, named "
    "groups, lazy or possessive repeats, other flags or other escapes."
)
_PUNCTUATION = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")  # escaped: always a literal
_SETS = frozenset("dDwWsS")
_COUNTED_REPEAT = regex.compile(r"\{([0-9]+)(,([0-9]*))?\}")


class PatternTooSlow(ValueError):
    """The engine ran out of memory or stack on a pattern; it reads as a timeout."""

    def __init__(self) -> None:
        super().__init__("The pattern took too long to evaluate.")


class _Unsupported(Exception):
    def __init__(self, sentence: str = UNSUPPORTED_SENTENCE) -> None:
        super().__init__(sentence)
        self.sentence = sentence


class _Invalid(Exception):
    pass


def _class_end(p: str, i: int) -> int:
    """Index just past the character class that opens at p[i] == '['."""
    i += 1
    if p.startswith("^", i):
        i += 1
    items: list[tuple[str, str]] = []  # ("char", c), ("set", ""), ("dash", "-")
    while True:
        if i >= len(p):
            raise _Invalid
        c = p[i]
        if c == "]":
            break
        if c == "[" or p[i : i + 2] in ("&&", "--", "||", "~~"):
            raise _Unsupported
        if c == "\\":
            e = p[i + 1 : i + 2]
            if not e:
                raise _Invalid
            if e in _PUNCTUATION:
                items.append(("char", e))
            elif e in "nt":
                items.append(("char", "\n" if e == "n" else "\t"))
            elif e in _SETS:
                items.append(("set", ""))
            else:
                raise _Unsupported
            i += 2
            continue
        items.append(("dash", c) if c == "-" else ("char", c))
        i += 1
    if not items:
        raise _Unsupported
    k = 0
    while k < len(items):
        kind, lo = items[k]
        if kind == "char" and k + 2 < len(items) and items[k + 1][0] == "dash":
            hi_kind, hi = items[k + 2]
            if hi_kind != "char":
                raise _Unsupported
            if hi < lo:
                raise _Invalid
            k += 3
        elif kind == "dash" and 0 < k < len(items) - 1:
            raise _Unsupported  # a dash that is neither a range nor at either end
        else:
            k += 1
    return i + 1


def _check_syntax(p: str) -> None:
    """Raise _Unsupported / _Invalid unless `p` uses only the whitelisted syntax."""
    i = 4 if p.startswith("(?i)") else 0
    depth = counted = 0
    repeatable = False  # whether the previous token can take a repeat
    while i < len(p):
        c = p[i]
        if c == "\\":
            e = p[i + 1 : i + 2]
            if not e:
                raise _Invalid
            if e in _PUNCTUATION or e in _SETS or e in "nt":
                repeatable = True
            elif e in "bB":
                repeatable = False
            else:
                raise _Unsupported
            i += 2
        elif c == "[":
            i = _class_end(p, i)
            repeatable = True
        elif c == "(":
            if p.startswith("(?:", i):
                i += 3
            elif p.startswith("(?", i):
                raise _Unsupported
            else:
                i += 1
            depth += 1
            if depth > MAX_GROUP_DEPTH:
                raise _Unsupported
            repeatable = False
        elif c == ")":
            if depth == 0:
                raise _Invalid
            depth -= 1
            i += 1
            repeatable = True
        elif c in "?*+":
            if not repeatable:
                raise _Unsupported
            i += 1
            repeatable = False
        elif c == "{":
            m = _COUNTED_REPEAT.match(p, i)
            if not m or not repeatable:
                raise _Unsupported
            counted += 1
            bounds = [b for b in (m[1], m[3]) if b]
            if counted > MAX_REPEATS or any(len(b) > 3 or int(b) > MAX_REPEAT for b in bounds):
                raise _Unsupported(REPEATS_SENTENCE)
            if m[3] and int(m[3]) < int(m[1]):
                raise _Invalid
            i = m.end()
            repeatable = False
        elif c in "]}":
            raise _Unsupported
        elif c in "^$|":
            i += 1
            repeatable = False
        else:  # '.' or a plain character
            i += 1
            repeatable = True
    if depth:
        raise _Invalid


def vet_pattern(pattern: Any) -> None:
    """Raise ValueError unless `pattern` is a short regex that uses only the whitelisted
    syntax (PATTERN_SYNTAX) and compiles. Run before compiling ANY model- or PRD-supplied
    pattern: anything the whitelist doesn't name (escapes like \\p{..}, recursion, huge
    counted repeats) can take unbounded time and memory in the regex engine."""
    if not isinstance(pattern, str):
        raise ValueError("A pattern must be a string.")  # noqa: TRY004 (pydantic)
    if len(pattern) > MAX_PATTERN:
        raise ValueError(f"A pattern can't be longer than {MAX_PATTERN} characters.")
    invalid = f"The pattern '{pattern}' isn't a valid regular expression"
    try:
        _check_syntax(pattern)
    except _Unsupported as e:
        raise ValueError(e.sentence) from None
    except _Invalid:
        raise ValueError(invalid) from None
    try:
        regex.compile(pattern)
    except regex.error:
        raise ValueError(invalid) from None
    except (MemoryError, RecursionError):
        raise PatternTooSlow from None


def search(pattern: str, text: str, deadline: float) -> bool:
    """regex.search bounded by `deadline` (a time.monotonic() value). Raises TimeoutError
    once the deadline has passed (or the engine runs out of memory or stack), and ValueError
    for a pattern that fails `vet_pattern`."""
    try:
        vet_pattern(pattern)
    except PatternTooSlow:
        raise TimeoutError from None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    try:
        return regex.search(pattern, text, timeout=remaining) is not None
    except (MemoryError, RecursionError):
        raise TimeoutError from None


# ---- pattern whitelist end ----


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
