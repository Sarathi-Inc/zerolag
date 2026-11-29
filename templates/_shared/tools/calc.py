"""Vendored from Zerolag's services/zerolag/zerolag/tools/calc.py: keep identical (templates/test_vendored_tools.py checks).

Safe arithmetic: an AST walker, never eval."""

import ast
import math

MAX_CHARS = 200
MAX_NODES = 200
MAX_EXPONENT = 1000
MAX_MAGNITUDE = 1e308

UNSUPPORTED = "That calculation isn't supported."
TOO_LARGE = "That number is too large."


class CalcError(Exception):
    pass


def _bad() -> CalcError:
    return CalcError(UNSUPPORTED)


def _check(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad()
    if isinstance(value, float) and math.isnan(value):
        raise _bad()
    if abs(value) > MAX_MAGNITUDE:
        raise CalcError(TOO_LARGE)
    return value


def _sqrt(x):
    if x < 0:
        raise _bad()
    return math.sqrt(x)


def _round(x, n=0):
    if not isinstance(n, int) or abs(n) > 100:
        raise _bad()
    return round(x, n)


def _minmax(fn):
    def inner(*args):
        if not args:
            raise _bad()
        return fn(args)

    return inner


_FUNCS = {
    "sqrt": _sqrt,
    "abs": abs,
    "round": _round,
    "min": _minmax(min),
    "max": _minmax(max),
    "floor": math.floor,
    "ceil": math.ceil,
}
_NAMES = {"pi": math.pi, "e": math.e}


def _binop(op, a, b):
    if isinstance(op, ast.Add):
        return a + b
    if isinstance(op, ast.Sub):
        return a - b
    if isinstance(op, ast.Mult):
        return a * b
    if isinstance(op, ast.Div):
        return a / b
    if isinstance(op, ast.FloorDiv):
        return a // b
    if isinstance(op, ast.Mod):
        return a % b
    if isinstance(op, ast.Pow):
        if abs(b) > MAX_EXPONENT:
            raise CalcError(TOO_LARGE)
        # Estimate size first so nothing huge is ever built.
        big = isinstance(a, int) and isinstance(b, int) and b > 0 and a not in (0, 1, -1)
        if big and b * math.log10(abs(a)) > 308:
            raise CalcError(TOO_LARGE)
        return a**b
    raise _bad()


def _eval(node):
    if isinstance(node, ast.Constant):
        return _check(node.value)
    if isinstance(node, ast.Name):
        if node.id in _NAMES:
            return _NAMES[node.id]
        raise _bad()
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        v = _eval(node.operand)
        return _check(-v if isinstance(node.op, ast.USub) else +v)
    if isinstance(node, ast.BinOp):
        return _check(_binop(node.op, _eval(node.left), _eval(node.right)))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS or node.keywords:
            raise _bad()
        return _check(_FUNCS[node.func.id](*[_eval(a) for a in node.args]))
    raise _bad()


def evaluate(expr: str) -> float | int:
    if not isinstance(expr, str) or not expr.strip() or len(expr) > MAX_CHARS:
        raise _bad()
    try:
        tree = ast.parse(expr.strip(), mode="eval")
        # MAX_NODES counts expression nodes (operands, operators applied, calls, names),
        # not operator tokens or load contexts.
        if sum(isinstance(n, ast.expr) for n in ast.walk(tree)) > MAX_NODES:
            raise _bad()
        value = _eval(tree.body)
        # Integers beyond 2**53 lose precision in JSON clients; hand back a float.
        return float(value) if isinstance(value, int) and abs(value) > 2**53 else value
    except CalcError:
        raise
    except OverflowError:
        raise CalcError(TOO_LARGE) from None
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, RecursionError, MemoryError):
        raise _bad() from None
