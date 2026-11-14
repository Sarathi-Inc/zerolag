import pytest

from agent_engine.cel_eval import CelEvalError, evaluate

ENV = {
    "input": {
        "amount": 1500.0,
        "count": 3,
        "currency": "USD",
        "tags": ["vip", "eu"],
        "customer": {"tier": "gold"},
        "note": None,
        "flag": True,
    }
}


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("input.amount > 1000.0", True),
        ("input.count >= 4", False),
        ('input.currency == "USD" && input.count == 3', True),
        ('input.currency in ["EUR", "GBP"]', False),
        ('"vip" in input.tags', True),
        ('"tier" in input.customer', True),
        ("has(input.customer.tier)", True),
        ("has(input.risk)", False),
        ("has(input.risk) && input.risk == 'high'", False),  # error on the right is absorbed
        ("!has(input.risk) || input.risk == 'high'", True),
        ("input.note == null", True),
        ("size(input.tags) == 2 && input.tags.size() == 2", True),
        ("input.currency.startsWith('U') && input.currency.endsWith('D')", True),
        ('input.tags.exists(t, t == "eu")', True),
        ('input.tags.all(t, t.contains("v"))', False),
        ("input.count > -1", True),
        ("input.flag == true", True),
        ("input.count == 3.0", True),  # numbers compare by value at run time
        ("input.flag == 1", False),  # bool is never a number
    ],
)
def test_evaluate(expr, expected):
    assert evaluate(expr, ENV) is expected


@pytest.mark.parametrize(
    "expr",
    [
        "input.risk == 'high'",  # missing field
        "input.currency > 1",  # incomparable types
        "input.tags[5] == 'x'",  # out of range
        "input.count",  # not a bool
        "input.note.startsWith('x')",  # null receiver
    ],
)
def test_evaluation_errors(expr):
    with pytest.raises(CelEvalError):
        evaluate(expr, ENV)
