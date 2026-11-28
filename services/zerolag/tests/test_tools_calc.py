import time

import pytest

from zerolag.tools.calc import CalcError, evaluate

UNSUPPORTED = "That calculation isn't supported."
LARGE = "That number is too large."


def test_arithmetic():
    assert evaluate("2+3*4") == 14
    assert evaluate("(1.1+2.2)*3") == pytest.approx(9.9)
    assert evaluate("sqrt(16)") == 4
    assert evaluate("-2 ** 2") == -4
    assert evaluate("7 // 2 + 7 % 4") == 6
    assert evaluate("max(1, 5, 3) + min(2, 9) + abs(-1)") == 8
    assert evaluate("round(2.567, 1)") == 2.6
    assert evaluate("floor(2.9) + ceil(2.1)") == 5
    assert evaluate("pi") == pytest.approx(3.14159265)
    assert evaluate("e") == pytest.approx(2.71828182)


def test_huge_power_is_too_large_and_fast():
    t = time.perf_counter()
    with pytest.raises(CalcError) as exc:
        evaluate("9**9**9")
    assert str(exc.value) == LARGE
    assert time.perf_counter() - t < 0.1


def test_magnitude_limit():
    with pytest.raises(CalcError) as exc:
        evaluate("10**400")
    assert str(exc.value) == LARGE
    with pytest.raises(CalcError) as exc:
        evaluate("1e308 * 10")
    assert str(exc.value) == LARGE


CASES = [
    "__import__('os')",
    "().__class__",
    "'a'",
    "True",
    "x + 1",
    "1 +",
    "",
    "1/0",
    "sqrt(-1)",
    "sqrt(x=4)",
    "abs.__call__(1)",
    "[1][0]",
    "1 if 1 else 2",
    "lambda: 1",
    "max()",
    "1 < 2",
    "(" * 150 + "1" + ")" * 150,
    "1" * 201,
    "+".join(["1"] * 120),
]


@pytest.mark.parametrize("expr", CASES)
def test_unsupported(expr):
    with pytest.raises(CalcError) as exc:
        evaluate(expr)
    assert str(exc.value) == UNSUPPORTED


@pytest.mark.parametrize("expr", ["2 ** 1001", "10**400", "9**9**9", "1e308 * 10"])
def test_too_large(expr):
    with pytest.raises(CalcError) as exc:
        evaluate(expr)
    assert str(exc.value) == LARGE


def test_node_limit_counts_expressions_only():
    assert evaluate("+".join(["1"] * 99)) == 99  # 99 operands + 98 operators = 197 nodes
    with pytest.raises(CalcError):
        evaluate("+".join(["1"] * 101))


def test_big_ints_become_floats():
    assert evaluate("2**53") == 2**53 and isinstance(evaluate("2**53"), int)
    assert isinstance(evaluate("2**60"), float)


def test_unsupported_sentences():
    for expr in ["__import__('os')", "().__class__", "1" * 201]:
        with pytest.raises(CalcError) as exc:
            evaluate(expr)
        assert str(exc.value) == UNSUPPORTED
