"""Evaluator for the V1 CEL subset (ADR 0003).

Expressions are already checked at publish time; this evaluates them against
plain JSON data. Errors (a missing field, a type mismatch) raise `CelEvalError`.
As in CEL, `&&` and `||` absorb errors when the other side decides the result:
`false && <error>` is false and `true || <error>` is true.
"""

from __future__ import annotations

from typing import Any

from agent_spec.validation.cel import (
    BoolOp,
    Call,
    Expr,
    Ident,
    IndexExpr,
    ListLit,
    Lit,
    Not,
    Rel,
    Select,
    parse,
)


class CelEvalError(Exception):
    pass


_MISSING = object()


def _is_num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if _is_num(a) and _is_num(b):
        return a == b
    if type(a) is not type(b) and not (a is None or b is None):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_eq(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_eq(a[k], b[k]) for k in a)
    return a == b


class _Evaluator:
    def __init__(self, env: dict[str, Any]) -> None:
        self.env = env

    def eval(self, e: Expr) -> Any:
        match e:
            case Lit(value=v):
                return v
            case Ident(name=n):
                if n not in self.env:
                    raise CelEvalError(f"unknown identifier '{n}'")
                return self.env[n]
            case Select(operand=o, field=f):
                v = self.eval(o)
                if not isinstance(v, dict):
                    raise CelEvalError(f"'{f}' is not available: the value is not an object")
                if f not in v:
                    raise CelEvalError(f"no such key: '{f}'")
                return v[f]
            case IndexExpr(operand=o, index=idx):
                v = self.eval(o)
                key = idx.value
                if isinstance(v, list) and isinstance(key, int) and not isinstance(key, bool):
                    if not 0 <= key < len(v):
                        raise CelEvalError(f"index {key} out of range")
                    return v[key]
                if isinstance(v, dict) and isinstance(key, str):
                    if key not in v:
                        raise CelEvalError(f"no such key: '{key}'")
                    return v[key]
                raise CelEvalError("invalid index")
            case Not(operand=o):
                return not self._bool(self.eval(o))
            case BoolOp(op=op, operands=ops):
                return self._bool_op(op, ops)
            case Rel():
                return self._rel(e)
            case ListLit(items=items):
                return [self.eval(i) for i in items]
            case Call():
                return self._call(e)
        raise CelEvalError(f"unsupported expression: {e!r}")  # pragma: no cover

    def _bool(self, v: Any) -> bool:
        if not isinstance(v, bool):
            raise CelEvalError(f"expected bool, got {type(v).__name__}")
        return v

    def _bool_op(self, op: str, ops: tuple[Expr, ...]) -> bool:
        decisive = op == "||"  # the value that short-circuits: true for ||, false for &&
        error: CelEvalError | None = None
        for o in ops:
            try:
                if self._bool(self.eval(o)) is decisive:
                    return decisive
            except CelEvalError as exc:
                error = error or exc
        if error is not None:
            raise error
        return not decisive

    def _rel(self, e: Rel) -> bool:
        left = self.eval(e.left)
        right = self.eval(e.right)
        if e.op == "==":
            return _eq(left, right)
        if e.op == "!=":
            return not _eq(left, right)
        if e.op == "in":
            if isinstance(right, list):
                return any(_eq(left, x) for x in right)
            if isinstance(right, dict):
                return left in right
            raise CelEvalError("'in' needs a list or map")
        comparable = (_is_num(left) and _is_num(right)) or (
            isinstance(left, str) and isinstance(right, str)
        )
        if not comparable:
            raise CelEvalError(f"cannot compare {type(left).__name__} with {type(right).__name__}")
        return {
            "<": left < right,
            "<=": left <= right,
            ">": left > right,
            ">=": left >= right,
        }[e.op]

    def _call(self, e: Call) -> Any:
        fn = e.function
        if e.target is None:
            if fn == "has":
                sel = e.args[0]
                if not isinstance(sel, Select):
                    raise CelEvalError("has() needs a field selection")
                base = self.eval(sel.operand)
                if not isinstance(base, dict):
                    raise CelEvalError("has() needs an object")
                return sel.field in base
            if fn == "size":
                return self._size(self.eval(e.args[0]))
            raise CelEvalError(f"function '{fn}' is not available")
        target = self.eval(e.target)
        if fn == "size":
            return self._size(target)
        if fn in ("startsWith", "endsWith", "contains"):
            arg = self.eval(e.args[0])
            if not isinstance(target, str) or not isinstance(arg, str):
                raise CelEvalError(f"{fn}() needs strings")
            return {
                "startsWith": target.startswith,
                "endsWith": target.endswith,
                "contains": target.__contains__,
            }[fn](arg)
        if fn in ("all", "exists"):
            if not isinstance(target, list):
                raise CelEvalError(f"{fn}() needs a list")
            var = e.args[0]
            if not isinstance(var, Ident):
                raise CelEvalError(f"{fn}() needs a variable")
            decisive = fn == "exists"
            error: CelEvalError | None = None
            saved = self.env.get(var.name, _MISSING)
            try:
                for item in target:
                    self.env[var.name] = item
                    try:
                        if self._bool(self.eval(e.args[1])) is decisive:
                            return decisive
                    except CelEvalError as exc:
                        error = error or exc
            finally:
                if saved is _MISSING:
                    self.env.pop(var.name, None)
                else:
                    self.env[var.name] = saved
            if error is not None:
                raise error
            return not decisive
        raise CelEvalError(f"function '{fn}' is not available")

    def _size(self, v: Any) -> int:
        if isinstance(v, str | list | dict):
            return len(v)
        raise CelEvalError("size() needs a string, list or map")


def evaluate(source: str, env: dict[str, Any]) -> bool:
    """Evaluate a condition expression. Raises CelEvalError on any error."""
    result = _Evaluator(dict(env)).eval(parse(source))
    if not isinstance(result, bool):
        raise CelEvalError(f"condition evaluated to {type(result).__name__}, not bool")
    return result
