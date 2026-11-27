"""Bounded JSON Schema handling for model-written schemas: depth and pattern-length caps, and
a validator whose regex keywords run on the `regex` engine with a timeout (stdlib `re` has
none, so a crafted `pattern` could hang a build)."""

from typing import Any

import regex
from jsonschema import Draft202012Validator, ValidationError, validators
from jsonschema._utils import extras_msg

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


def _valid(errors: Any) -> bool:
    return next(iter(errors), None) is None


def _additional_properties(validator: Any, ap: Any, instance: Any, schema: Any) -> Any:
    if not validator.is_type(instance, "object"):
        return
    props = schema.get("properties", {})
    patterns = list(schema.get("patternProperties", {}))
    extras = {k for k in instance if k not in props and not any(_search(p, k) for p in patterns)}
    if validator.is_type(ap, "object"):
        for extra in extras:
            yield from validator.descend(instance[extra], ap, path=extra)
    elif not ap and extras:
        if patterns:
            verb = "does" if len(extras) == 1 else "do"
            joined = ", ".join(repr(each) for each in sorted(extras))
            yield ValidationError(
                f"{joined} {verb} not match any of the regexes: "
                + ", ".join(repr(each) for each in sorted(patterns))
            )
        else:
            msg = "Additional properties are not allowed (%s %s unexpected)"
            yield ValidationError(msg % extras_msg(sorted(extras, key=str)))


def _evaluated_keys(validator: Any, instance: Any, schema: Any) -> list[Any]:
    """Port of jsonschema's find_evaluated_property_keys_by_schema, regexes via `_search`."""
    if validator.is_type(schema, "boolean"):
        return []
    keys: list[Any] = []
    for ref_key in ("$ref", "$dynamicRef"):
        ref = schema.get(ref_key)
        if ref is not None:
            resolved = validator._resolver.lookup(ref)
            keys += _evaluated_keys(
                validator.evolve(schema=resolved.contents, _resolver=resolved.resolver),
                instance,
                resolved.contents,
            )
    properties = schema.get("properties")
    if validator.is_type(properties, "object"):
        keys += properties.keys() & instance.keys()
    for keyword in ("additionalProperties", "unevaluatedProperties"):
        if (sub := schema.get(keyword)) is None:
            continue
        keys += [k for k, v in instance.items() if _valid(validator.descend(v, sub))]
    if "patternProperties" in schema:
        for prop in instance:
            for pattern in schema["patternProperties"]:
                if _search(pattern, prop):
                    keys.append(prop)
    for prop, sub in schema.get("dependentSchemas", {}).items():
        if prop in instance:
            keys += _evaluated_keys(validator, instance, sub)
    for keyword in ("allOf", "oneOf", "anyOf"):
        for sub in schema.get(keyword, []):
            if _valid(validator.descend(instance, sub)):
                keys += _evaluated_keys(validator, instance, sub)
    if "if" in schema:
        if validator.evolve(schema=schema["if"]).is_valid(instance):
            keys += _evaluated_keys(validator, instance, schema["if"])
            if "then" in schema:
                keys += _evaluated_keys(validator, instance, schema["then"])
        elif "else" in schema:
            keys += _evaluated_keys(validator, instance, schema["else"])
    return keys


def _unevaluated_properties(validator: Any, up: Any, instance: Any, schema: Any) -> Any:
    if not validator.is_type(instance, "object"):
        return
    evaluated = _evaluated_keys(validator, instance, schema)
    bad = []
    for prop in instance:
        if prop not in evaluated:
            for _ in validator.descend(instance[prop], up, path=prop, schema_path=prop):
                bad.append(prop)
    if bad:
        if up is False:
            msg = "Unevaluated properties are not allowed (%s %s unexpected)"
            yield ValidationError(msg % extras_msg(sorted(bad, key=str)))
        else:
            msg = (
                "Unevaluated properties are not valid under "
                "the given schema (%s %s unevaluated and invalid)"
            )
            yield ValidationError(msg % extras_msg(bad))


# No other keyword reaches `re`: propertyNames/dependentSchemas/etc. only descend, and the
# format checker is off by default (`format` is annotation-only without a FormatChecker).
SafeValidator = validators.extend(
    Draft202012Validator,
    {
        "pattern": _pattern,
        "patternProperties": _pattern_properties,
        "additionalProperties": _additional_properties,
        "unevaluatedProperties": _unevaluated_properties,
    },
)
