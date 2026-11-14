import pytest

from agent_spec.refs import Root, parse_reference
from agent_spec.validation.cel import CelSyntaxError, check_expression, depth, parse
from agent_spec.validation.schemas import walk

SCHEMA = {
    "type": "object",
    "required": ["amount", "count", "currency", "tags", "lines", "note"],
    "properties": {
        "amount": {"type": "number"},
        "count": {"type": "integer"},
        "currency": {"type": "string"},
        "risk": {"type": "string"},
        "note": {"type": ["string", "null"]},
        "flag": {"type": "boolean"},
        "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["sku"],
                "properties": {"sku": {"type": "string"}, "qty": {"type": "integer"}},
            },
        },
        "customer": {
            "type": "object",
            "properties": {"tier": {"type": "string"}},
        },
    },
}


def resolve(text):
    ref = parse_reference(text)
    assert ref.root is Root.INPUT
    return walk(SCHEMA, ref.segments)


def errors(expr: str) -> list[str]:
    return check_expression(expr, resolve)


@pytest.mark.parametrize(
    "expr",
    [
        "input.amount > 1000.0",
        "input.count >= 3",
        'input.currency == "USD" && input.amount < 10.5',
        'input.currency in ["USD", "EUR"]',
        '"vip" in input.tags',
        "!(input.count == 0)",
        "has(input.risk) && input.risk == 'high'",
        'has(input.customer) && has(input.customer.tier) && input.customer.tier == "gold"',
        "input.note != null && input.note.startsWith('urgent')",
        "input.note == null",
        "size(input.tags) > 0 || input.tags.size() == 0",
        'input.tags.exists(t, t == "vip")',
        'input.tags.all(t, t.contains("a"))',
        "input.count > -1",
    ],
)
def test_valid_expressions(expr):
    assert errors(expr) == []


@pytest.mark.parametrize(
    ("expr", "fragment"),
    [
        ("input.amount + 1.0 > 2.0", "arithmetic is not allowed"),
        ("input.count * 2 > 4", "arithmetic is not allowed"),
        ("input.count > 1 ? true : false", "ternary"),
        ('input.currency.matches("U.*")', "function 'matches' is not allowed"),
        ("int(input.amount) > 3", "function 'int' is not allowed"),
        ("now() > 0", "function 'now' is not allowed"),
        ("input.amount > 1000", "mixing int and double"),
        ('input.count == "3"', "compares int with string"),
        ("input.risk == 'high'", "may be absent; guard it with has"),
        ("input.note.startsWith('x')", "may be null"),
        ("input.customer.tier == 'gold'", "may be absent"),
        ("has(input.customer.tier)", "input.customer may be absent"),
        ("input.lines.exists(l, l.qty > 1)", "maxItems"),
        ("input.tags.exists(t, input.tags.exists(u, u == t))", "nested exists() is not allowed"),
        ("input.currency", "must evaluate to bool"),
        ("[1, 2] == input.tags", "list literals are only allowed"),
        ("1 < input.count < 3", "chained comparisons"),
        ("input.missing == 1", "may be absent"),  # open schema: allowed, but optional
        ("input.tags[0] == 'x'", "may be absent"),  # index needs minItems > 0 (ADR 0004)
        ("secrets.key == 'x'", "unknown identifier"),
        ("input.tags[input.count] == 'x'", "index must be a constant"),
        ("input.count >", "unexpected"),
        ("input.currency.startsWith(1)", "needs a string argument"),
        ("input.flag && input.count", "needs bool operands"),
    ],
)
def test_invalid_expressions(expr, fragment):
    found = errors(expr)
    assert any(fragment in e for e in found), found


def test_depth():
    assert depth(parse("input.a")) == 2
    assert depth(parse("input.a == 1 && (input.b || input.c)")) > depth(parse("input.a == 1"))


def test_syntax_error_type():
    with pytest.raises(CelSyntaxError):
        parse("input.a ==")
