"""Parser and static checker for the V1 CEL subset (ADR 0003).

The parser only accepts the allowlisted subset, so anything outside it (arithmetic,
regex, ternaries, custom functions, conversions, ...) fails with a clear message
before type checking starts.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..refs import Index, InvalidReferenceError, Key, Name, Segment
from .schemas import ANY, PathError, Resolved, Schema, json_types, walk

# --------------------------------------------------------------------------- AST


@dataclass(frozen=True)
class Lit:
    value: object
    kind: str  # bool | int | double | string | null


@dataclass(frozen=True)
class Ident:
    name: str


@dataclass(frozen=True)
class Select:
    operand: Expr
    field: str


@dataclass(frozen=True)
class IndexExpr:
    operand: Expr
    index: Lit


@dataclass(frozen=True)
class Call:
    target: Expr | None
    function: str
    args: tuple[Expr, ...]


@dataclass(frozen=True)
class ListLit:
    items: tuple[Expr, ...]


@dataclass(frozen=True)
class Not:
    operand: Expr


@dataclass(frozen=True)
class BoolOp:
    op: str  # && | ||
    operands: tuple[Expr, ...]


@dataclass(frozen=True)
class Rel:
    op: str
    left: Expr
    right: Expr


Expr = Lit | Ident | Select | IndexExpr | Call | ListLit | Not | BoolOp | Rel


class CelSyntaxError(ValueError):
    pass


# ------------------------------------------------------------------------ lexer

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<double>\d+\.\d+(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)
  | (?P<int>\d+)
  | (?P<string>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>\|\||&&|==|!=|<=|>=|[<>!()\[\].,])
  | (?P<forbidden>[-+*/%?:])
    """,
    re.VERBOSE,
)

_FORBIDDEN_HINT = {
    "-": "arithmetic is not allowed in conditions (ADR 0003); compute it in a transform node",
    "+": "arithmetic is not allowed in conditions (ADR 0003); compute it in a transform node",
    "*": "arithmetic is not allowed in conditions (ADR 0003); compute it in a transform node",
    "/": "arithmetic is not allowed in conditions (ADR 0003); compute it in a transform node",
    "%": "arithmetic is not allowed in conditions (ADR 0003); compute it in a transform node",
    "?": "the ternary operator is not allowed in conditions (ADR 0003)",
    ":": "the ternary operator is not allowed in conditions (ADR 0003)",
}

_ESCAPES = {"\\": "\\", '"': '"', "'": "'", "n": "\n", "t": "\t", "r": "\r"}


def _unquote(raw: str) -> str:
    body = raw[1:-1]
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            nxt = body[i + 1]
            if nxt not in _ESCAPES:
                raise CelSyntaxError(f"unsupported escape '\\{nxt}' in string literal")
            out.append(_ESCAPES[nxt])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    pos: int


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    while pos < len(source):
        m = _TOKEN.match(source, pos)
        if not m:
            raise CelSyntaxError(f"unexpected character {source[pos]!r} at position {pos}")
        kind = m.lastgroup or ""
        text = m.group()
        if kind == "forbidden":
            unary_minus = text == "-" and (not tokens or tokens[-1].text in _UNARY_CONTEXT)
            if not unary_minus:
                raise CelSyntaxError(_FORBIDDEN_HINT[text])
            kind = "op"
        if kind != "ws":
            tokens.append(Token(kind, text, pos))
        pos = m.end()
    tokens.append(Token("eof", "", pos))
    return tokens


_UNARY_CONTEXT = {"(", "[", ",", "==", "!=", "<", "<=", ">", ">=", "&&", "||", "!", "in"}

# ----------------------------------------------------------------------- parser

_REL_OPS = {"==", "!=", "<", "<=", ">", ">=", "in"}
_KEYWORDS = {"true", "false", "null", "in"}


class _Parser:
    def __init__(self, source: str) -> None:
        self.tokens = tokenize(source)
        self.i = 0

    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def take(self, text: str | None = None, kind: str | None = None) -> Token:
        t = self.tok
        if (text is not None and t.text != text) or (kind is not None and t.kind != kind):
            want = text or kind
            got = t.text or "end of expression"
            raise CelSyntaxError(f"expected {want!r} but found {got!r} at position {t.pos}")
        self.i += 1
        return t

    def at(self, text: str) -> bool:
        return self.tok.text == text and self.tok.kind in ("op", "ident")

    def parse(self) -> Expr:
        expr = self.or_()
        if self.tok.kind != "eof":
            raise CelSyntaxError(f"unexpected {self.tok.text!r} at position {self.tok.pos}")
        return expr

    def or_(self) -> Expr:
        items = [self.and_()]
        while self.at("||"):
            self.take()
            items.append(self.and_())
        return items[0] if len(items) == 1 else BoolOp("||", tuple(items))

    def and_(self) -> Expr:
        items = [self.rel()]
        while self.at("&&"):
            self.take()
            items.append(self.rel())
        return items[0] if len(items) == 1 else BoolOp("&&", tuple(items))

    def rel(self) -> Expr:
        left = self.unary()
        if self.tok.text in _REL_OPS:
            op = self.take().text
            right = self.unary()
            if self.tok.text in _REL_OPS:
                raise CelSyntaxError("chained comparisons are not allowed; use && between them")
            return Rel(op, left, right)
        return left

    def unary(self) -> Expr:
        if self.at("!"):
            self.take()
            return Not(self.unary())
        if self.at("-"):
            self.take()
            t = self.tok
            if t.kind not in ("int", "double"):
                raise CelSyntaxError(
                    "unary minus is only allowed on number literals; arithmetic is not allowed"
                )
            self.take()
            value = -int(t.text) if t.kind == "int" else -float(t.text)
            return Lit(value, t.kind)
        return self.member()

    def member(self) -> Expr:
        expr = self.primary()
        while True:
            if self.at("."):
                self.take()
                name = self.take(kind="ident").text
                if self.at("("):
                    expr = Call(expr, name, self.args())
                else:
                    expr = Select(expr, name)
            elif self.at("["):
                self.take()
                idx = self.primary()
                if not isinstance(idx, Lit) or idx.kind not in ("int", "string"):
                    raise CelSyntaxError("index must be a constant integer or string (ADR 0004)")
                self.take("]")
                expr = IndexExpr(expr, idx)
            else:
                return expr

    def args(self) -> tuple[Expr, ...]:
        self.take("(")
        items: list[Expr] = []
        if not self.at(")"):
            items.append(self.or_())
            while self.at(","):
                self.take()
                items.append(self.or_())
        self.take(")")
        return tuple(items)

    def primary(self) -> Expr:
        t = self.tok
        if t.kind == "int":
            self.take()
            return Lit(int(t.text), "int")
        if t.kind == "double":
            self.take()
            return Lit(float(t.text), "double")
        if t.kind == "string":
            self.take()
            return Lit(_unquote(t.text), "string")
        if t.kind == "ident":
            self.take()
            if t.text in ("true", "false"):
                return Lit(t.text == "true", "bool")
            if t.text == "null":
                return Lit(None, "null")
            if self.at("("):
                return Call(None, t.text, self.args())
            return Ident(t.text)
        if self.at("("):
            self.take()
            inner = self.or_()
            self.take(")")
            return inner
        if self.at("["):
            self.take()
            items: list[Expr] = []
            if not self.at("]"):
                items.append(self.or_())
                while self.at(","):
                    self.take()
                    items.append(self.or_())
            self.take("]")
            return ListLit(tuple(items))
        got = t.text or "end of expression"
        raise CelSyntaxError(f"unexpected {got!r} at position {t.pos}")


def parse(source: str) -> Expr:
    """Parse an expression in the V1 CEL subset. Raises CelSyntaxError."""
    return _Parser(source).parse()


def depth(expr: Expr) -> int:
    match expr:
        case Lit() | Ident():
            return 1
        case Select(operand=o) | Not(operand=o):
            return 1 + depth(o)
        case IndexExpr(operand=o):
            return 1 + depth(o)
        case Call(target=t, args=a):
            parts = [*a, t] if t is not None else list(a)
            return 1 + max((depth(p) for p in parts), default=0)
        case ListLit(items=items):
            return 1 + max((depth(i) for i in items), default=0)
        case BoolOp(operands=ops):
            return 1 + max(depth(o) for o in ops)
        case Rel(left=left, right=right):
            return 1 + max(depth(left), depth(right))
    raise AssertionError(expr)  # pragma: no cover


# ---------------------------------------------------------------------- checker

ROOTS = frozenset({"input", "nodes", "each", "run"})
_STRING_METHODS = {"startsWith", "endsWith", "contains"}
_MACROS = {"all", "exists"}

Resolver = Callable[[str], Resolved]
"""Resolves reference text (e.g. `nodes.x.output.y`) or raises with a message."""


@dataclass(frozen=True)
class _Path:
    """A reference or comprehension-variable path, used for guard matching."""

    root: str
    segments: tuple[str, ...]
    resolved: Resolved = field(compare=False)
    text: str = field(compare=False, default="")


@dataclass(frozen=True)
class CelType:
    kind: str  # bool | int | double | string | null | list | map | any
    schema: Schema = field(default_factory=dict)


_ANY = CelType("any")
_BOOL = CelType("bool")
_INT = CelType("int")
_STRING = CelType("string")

_JSON_TO_CEL = {
    "boolean": "bool",
    "integer": "int",
    "number": "double",
    "string": "string",
    "array": "list",
    "object": "map",
    "null": "null",
}


def _from_schema(schema: Schema) -> CelType:
    types = json_types(schema)
    if types is None:
        return CelType("any", schema)
    non_null = types - {"null"} or types
    if len(non_null) != 1:
        return CelType("any", schema)
    return CelType(_JSON_TO_CEL.get(next(iter(non_null)), "any"), schema)


class Checker:
    def __init__(self, resolve: Resolver) -> None:
        self.resolve = resolve
        self.errors: list[str] = []
        self.vars: dict[str, Schema] = {}
        self.in_macro = False

    def check(self, expr: Expr) -> None:
        result = self.type_of(expr, frozenset(), frozenset())
        if result.kind not in ("bool", "any"):
            self.errors.append(f"a condition must evaluate to bool, not {result.kind}")

    # --- paths -------------------------------------------------------------

    def _path(self, expr: Expr) -> _Path | None:
        """Turn a field-selection chain into a resolved path, or None on error."""
        chain: list[str] = []
        texts: list[str] = []
        segs: list[Segment] = []
        node: Expr = expr
        while isinstance(node, Select | IndexExpr):
            if isinstance(node, Select):
                chain.append(node.field)
                texts.append(f".{node.field}")
                segs.append(Name(node.field))
            else:
                v = node.index.value
                chain.append(str(v))
                if node.index.kind == "int":
                    texts.append(f"[{v}]")
                    segs.append(Index(int(v)))  # type: ignore[call-overload]
                else:
                    texts.append(f'["{v}"]')
                    segs.append(Key(str(v)))
            node = node.operand
        if not isinstance(node, Ident):
            self.errors.append("field selection is only allowed on references")
            return None
        chain.reverse()
        texts.reverse()
        segs.reverse()
        text = node.name + "".join(texts)
        if node.name in self.vars:
            try:
                resolved = walk(self.vars[node.name], tuple(segs))
            except PathError as exc:
                self.errors.append(f"{text}: {exc}")
                return None
            return _Path(node.name, tuple(chain), resolved, text)
        if node.name not in ROOTS:
            self.errors.append(
                f"unknown identifier '{node.name}'; references start with input, nodes, each or run"
            )
            return None
        try:
            resolved = self.resolve(text)
        except (PathError, InvalidReferenceError, ValueError) as exc:
            self.errors.append(str(exc))
            return None
        return _Path(node.name, tuple(chain), resolved, text)

    def _guard_ok(self, path: _Path, has: frozenset[_Path], nn: frozenset[_Path]) -> None:
        def covered(guards: frozenset[_Path], need: int) -> bool:
            return need == 0 or any(
                g.root == path.root
                and path.segments[: len(g.segments)] == g.segments
                and len(g.segments) >= need
                for g in guards
            )

        if not covered(has, path.resolved.absent_after):
            self.errors.append(
                f"{path.text} may be absent; guard it with has(...) joined by && (ADR 0003)"
            )
        elif not covered(nn, path.resolved.null_after):
            self.errors.append(f"{path.text} may be null; guard it with '!= null' joined by &&")

    # --- typing ------------------------------------------------------------

    def type_of(self, expr: Expr, has: frozenset[_Path], nn: frozenset[_Path]) -> CelType:
        match expr:
            case Lit(kind=kind):
                return CelType(kind)
            case Ident(name=name):
                if name in self.vars:
                    return _from_schema(self.vars[name])
                if name in ROOTS:
                    self.errors.append(f"'{name}' must be followed by a field")
                else:
                    self.errors.append(f"unknown identifier '{name}'")
                return _ANY
            case Select() | IndexExpr():
                path = self._path(expr)
                if path is None:
                    return _ANY
                self._guard_ok(path, has, nn)
                return _from_schema(path.resolved.schema)
            case Not(operand=o):
                self._expect_bool(self.type_of(o, has, nn), "!")
                return _BOOL
            case BoolOp(op="&&", operands=ops):
                flat = _flatten_and(ops)
                g_has, g_nn = set(has), set(nn)
                for o in flat:
                    self._collect_guard(o, g_has, g_nn)
                for o in flat:
                    self._expect_bool(self.type_of(o, frozenset(g_has), frozenset(g_nn)), "&&")
                return _BOOL
            case BoolOp(op="||", operands=ops):
                for o in ops:
                    self._expect_bool(self.type_of(o, has, nn), "||")
                return _BOOL
            case Rel():
                return self._rel(expr, has, nn)
            case ListLit():
                self.errors.append("list literals are only allowed on the right of 'in'")
                return CelType("list")
            case Call():
                return self._call(expr, has, nn)
        raise AssertionError(expr)  # pragma: no cover

    def _expect_bool(self, t: CelType, op: str) -> None:
        if t.kind not in ("bool", "any"):
            self.errors.append(f"'{op}' needs bool operands, got {t.kind}")

    def _collect_guard(self, expr: Expr, has: set[_Path], nn: set[_Path]) -> None:
        if isinstance(expr, Call) and expr.target is None and expr.function == "has":
            if len(expr.args) == 1 and isinstance(expr.args[0], Select):
                errors_before = len(self.errors)
                path = self._path(expr.args[0])
                del self.errors[errors_before:]  # reported when the has() itself is checked
                if path:
                    has.add(path)
        elif isinstance(expr, Rel) and expr.op == "!=":
            side = (
                expr.left if _is_null(expr.right) else expr.right if _is_null(expr.left) else None
            )
            if isinstance(side, Select | IndexExpr):
                errors_before = len(self.errors)
                path = self._path(side)
                del self.errors[errors_before:]
                if path:
                    nn.add(path)

    def _rel(self, expr: Rel, has: frozenset[_Path], nn: frozenset[_Path]) -> CelType:
        op = expr.op
        if op == "in":
            left = self.type_of(expr.left, has, nn)
            if isinstance(expr.right, ListLit):
                for item in expr.right.items:
                    self._same(left, self.type_of(item, has, nn), "in")
                return _BOOL
            right = self.type_of(expr.right, has, nn)
            if right.kind == "list":
                items = right.schema.get("items", ANY)
                self._same(left, _from_schema(items if isinstance(items, dict) else ANY), "in")
            elif right.kind == "map":
                self._same(left, _STRING, "in")
            elif right.kind != "any":
                self.errors.append(f"'in' needs a list or map on the right, got {right.kind}")
            return _BOOL
        null_cmp = op in ("==", "!=") and (_is_null(expr.left) or _is_null(expr.right))
        left = self.type_of(expr.left, has, nn | _nn_self(self, expr) if null_cmp else nn)
        right = self.type_of(expr.right, has, nn | _nn_self(self, expr) if null_cmp else nn)
        if null_cmp:
            return _BOOL
        if op in ("==", "!="):
            self._same(left, right, op)
        else:
            if "any" not in (left.kind, right.kind) and (
                left.kind != right.kind or left.kind not in ("int", "double", "string")
            ):
                self.errors.append(
                    f"'{op}' compares {left.kind} with {right.kind}; both sides must be int, "
                    "both double or both string (mixing int and double is not allowed)"
                )
        return _BOOL

    def _same(self, a: CelType, b: CelType, op: str) -> None:
        if "any" in (a.kind, b.kind) or a.kind == b.kind:
            return
        hint = ""
        if {a.kind, b.kind} == {"int", "double"}:
            hint = "; write the literal as a double (e.g. 1000.0) or an int to match the field"
        self.errors.append(f"'{op}' compares {a.kind} with {b.kind}{hint}")

    def _call(self, expr: Call, has: frozenset[_Path], nn: frozenset[_Path]) -> CelType:
        fn, args, target = expr.function, expr.args, expr.target
        if target is None:
            if fn == "has":
                if len(args) != 1 or not isinstance(args[0], Select):
                    self.errors.append("has() takes one field selection, e.g. has(input.risk)")
                    return _BOOL
                sel = args[0]
                if isinstance(sel.operand, Select | IndexExpr):
                    operand_path = self._path(sel.operand)
                    if operand_path:
                        self._guard_ok(operand_path, has, nn)
                self._path(sel)
                return _BOOL
            if fn == "size":
                if len(args) != 1:
                    self.errors.append("size() takes one argument")
                    return _INT
                self._sizeable(self.type_of(args[0], has, nn))
                return _INT
            self.errors.append(f"function '{fn}' is not allowed in conditions (ADR 0003)")
            return _ANY
        if fn == "size" and not args:
            self._sizeable(self.type_of(target, has, nn))
            return _INT
        if fn in _STRING_METHODS:
            t = self.type_of(target, has, nn)
            if t.kind not in ("string", "any"):
                self.errors.append(f"{fn}() is only allowed on strings, got {t.kind}")
            if len(args) != 1:
                self.errors.append(f"{fn}() takes one argument")
            else:
                a = self.type_of(args[0], has, nn)
                if a.kind not in ("string", "any"):
                    self.errors.append(f"{fn}() needs a string argument, got {a.kind}")
            return _BOOL
        if fn in _MACROS:
            return self._macro(expr, has, nn)
        self.errors.append(f"function '{fn}' is not allowed in conditions (ADR 0003)")
        return _ANY

    def _sizeable(self, t: CelType) -> None:
        if t.kind not in ("string", "list", "map", "any"):
            self.errors.append(f"size() needs a string, list or map, got {t.kind}")

    def _macro(self, expr: Call, has: frozenset[_Path], nn: frozenset[_Path]) -> CelType:
        fn = expr.function
        if self.in_macro:
            self.errors.append(f"nested {fn}() is not allowed (ADR 0003)")
            return _BOOL
        if len(expr.args) != 2 or not isinstance(expr.args[0], Ident):
            self.errors.append(f"{fn}() takes a variable and a predicate, e.g. x.{fn}(v, v > 0)")
            return _BOOL
        var = expr.args[0].name
        if var in ROOTS or var in _KEYWORDS:
            self.errors.append(f"'{var}' cannot be used as a {fn}() variable")
            return _BOOL
        if expr.target is None:  # pragma: no cover - macros are always methods
            return _BOOL
        target = self.type_of(expr.target, has, nn)
        if target.kind != "list":
            self.errors.append(f"{fn}() is only allowed on lists, got {target.kind}")
            return _BOOL
        if "maxItems" not in target.schema:
            self.errors.append(f"{fn}() needs a list whose schema declares maxItems (ADR 0003)")
        items = target.schema.get("items", ANY)
        self.vars[var] = items if isinstance(items, dict) else ANY
        self.in_macro = True
        try:
            self._expect_bool(self.type_of(expr.args[1], frozenset(), frozenset()), fn)
        finally:
            self.in_macro = False
            del self.vars[var]
        return _BOOL


def _nn_self(checker: Checker, expr: Rel) -> frozenset[_Path]:
    """`x == null` / `x != null` may itself read a nullable x without a guard."""
    side = expr.left if _is_null(expr.right) else expr.right
    if isinstance(side, Select | IndexExpr):
        before = len(checker.errors)
        path = checker._path(side)
        del checker.errors[before:]
        if path:
            return frozenset({path})
    return frozenset()


def _is_null(expr: Expr) -> bool:
    return isinstance(expr, Lit) and expr.kind == "null"


def _flatten_and(ops: tuple[Expr, ...]) -> list[Expr]:
    out: list[Expr] = []
    for o in ops:
        if isinstance(o, BoolOp) and o.op == "&&":
            out.extend(_flatten_and(o.operands))
        else:
            out.append(o)
    return out


def check_expression(source: str, resolve: Resolver) -> list[str]:
    """Parse and type-check a condition expression. Returns error messages."""
    try:
        expr = parse(source)
    except CelSyntaxError as exc:
        return [str(exc)]
    checker = Checker(resolve)
    checker.check(expr)
    # de-duplicate while keeping order
    return list(dict.fromkeys(checker.errors))
