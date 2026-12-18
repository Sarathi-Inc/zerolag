"""Whether an SQL query is clearly read-only, so an app's SQL action may run as a read.

Conservative on purpose: anything unclear is not a read (it then waits for approval, as
before). A query is a read only when it is one statement that starts with SELECT or WITH,
holds no word that writes, locks or changes the session, names none of Supabase's secret
or login tables, and calls only functions from a list of common pure ones (a SELECT can call
a function that writes). Block comments are refused outright: Postgres nests them, and a
lexer that disagrees with it by one character can hide a second statement.

`classify_sql` goes further, from Postgres's own parse tree (libpg_query, through pgparse):
a read, an insert or upsert into one table, an update of rows the `WHERE` names, or
destructive (with the reason shown on the card). Anything it can't fully check is
destructive, so it waits for the owner. It can't see what a trigger or a function in the
owner's database does; a per-agent database login is the planned defence for that.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal

import pgparse

# Words that write, lock, or change the session or the plan, anywhere outside quoted text.
_WRITE_WORDS = frozenset(
    [
        "insert",
        "update",
        "delete",
        "merge",
        "upsert",
        "create",
        "alter",
        "drop",
        "truncate",
        "grant",
        "revoke",
        "copy",
        "call",
        "do",
        "execute",
        "prepare",
        "deallocate",
        "lock",
        "vacuum",
        "analyze",
        "refresh",
        "cluster",
        "reindex",
        "comment",
        "security",
        "set",
        "reset",
        "notify",
        "listen",
        "unlisten",
        "discard",
        "into",
        "share",
        "returning",
        "import",
        "load",
        "checkpoint",
    ]
)

# Schemas and tables that hold secrets or logins: reading them waits for approval.
_DENIED_NAMES = frozenset(
    ["auth", "vault", "pgsodium", "pg_authid", "pg_shadow", "pg_user_mappings", "pg_stat_activity"]
)
# Never reached by a call that runs without asking: Supabase's own schemas hold keys (cron
# commands, HTTP request headers) or run code (cron jobs, outgoing HTTP, hooks).
_DENIED_WRITE_SCHEMAS = _DENIED_NAMES | {
    "storage",
    "information_schema",
    "pg_catalog",
    "cron",
    "net",
    "supabase_functions",
    "supabase_migrations",
    "realtime",
    "_realtime",
    "graphql",
    "graphql_public",
    "extensions",
    "pgbouncer",
    "pgmq",
}

# Words that may stand before "(" without being a function call.
_PAREN_WORDS = frozenset(
    [
        "select",
        "with",
        "as",
        "in",
        "exists",
        "any",
        "all",
        "some",
        "values",
        "over",
        "filter",
        "within",
        "group",
        "on",
        "using",
        "cast",
        "and",
        "or",
        "not",
        "from",
        "join",
        "where",
        "when",
        "then",
        "else",
        "by",
        "is",
        "like",
        "ilike",
        "between",
        "having",
        "limit",
        "offset",
        "union",
        "intersect",
        "except",
        "distinct",
        "lateral",
        "row",
        "array",
        "interval",
        "case",
        "end",
        "numeric",
        "decimal",
        "varchar",
        "char",
        "character",
        "timestamp",
        "timestamptz",
        "time",
        "timetz",
        "bit",
        "varbit",
    ]
)

# Common pure functions an answer from data needs.
_FUNCTIONS = frozenset(
    [
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "lower",
        "upper",
        "trim",
        "ltrim",
        "rtrim",
        "btrim",
        "length",
        "char_length",
        "octet_length",
        "substring",
        "substr",
        "replace",
        "position",
        "strpos",
        "left",
        "right",
        "concat",
        "concat_ws",
        "split_part",
        "initcap",
        "reverse",
        "format",
        "regexp_replace",
        "regexp_match",
        "regexp_matches",
        "regexp_split_to_array",
        "starts_with",
        "now",
        "date_trunc",
        "date_part",
        "extract",
        "age",
        "to_char",
        "to_date",
        "to_timestamp",
        "to_number",
        "make_date",
        "make_time",
        "make_timestamp",
        "make_interval",
        "justify_days",
        "justify_hours",
        "date_bin",
        "round",
        "floor",
        "ceil",
        "ceiling",
        "abs",
        "mod",
        "power",
        "sqrt",
        "trunc",
        "sign",
        "string_agg",
        "array_agg",
        "json_agg",
        "jsonb_agg",
        "json_object_agg",
        "jsonb_object_agg",
        "json_build_object",
        "jsonb_build_object",
        "json_build_array",
        "jsonb_build_array",
        "to_json",
        "to_jsonb",
        "json_array_elements",
        "jsonb_array_elements",
        "json_array_elements_text",
        "jsonb_array_elements_text",
        "json_each",
        "jsonb_each",
        "json_each_text",
        "jsonb_each_text",
        "json_extract_path_text",
        "jsonb_extract_path_text",
        "json_array_length",
        "jsonb_array_length",
        "jsonb_typeof",
        "json_typeof",
        "array_length",
        "array_to_string",
        "string_to_array",
        "unnest",
        "cardinality",
        "row_number",
        "rank",
        "dense_rank",
        "ntile",
        "lag",
        "lead",
        "first_value",
        "last_value",
        "percent_rank",
        "cume_dist",
        "percentile_cont",
        "percentile_disc",
        "mode",
        "stddev",
        "stddev_pop",
        "stddev_samp",
        "variance",
        "var_pop",
        "var_samp",
        "bool_and",
        "bool_or",
        "every",
    ]
)

_WORD = re.compile(r"[a-z_][a-z0-9_]*")
_CALL = re.compile(r"(\.\s*)?([a-z_][a-z0-9_]*)\s*\(")


def _code(sql: str) -> str | None:
    """The query with comments removed, string literals as `''` and quoted names as `"q"`,
    lower-cased; None when it can't be read safely (any block comment, an unterminated
    quote, a backslash inside a literal, a quoted secret name, or any `$`). A line comment
    ends at a line feed or a carriage return, as in Postgres."""
    if "/*" in sql or re.search(r"u&['\"]", sql, re.IGNORECASE):
        return None  # block comments; Unicode-escaped names and strings
    sql = sql.replace("\r", "\n")
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        two = sql[i : i + 2]
        if two == "--":
            end = sql.find("\n", i)
            i = n if end < 0 else end
            out.append(" ")
        elif ch in "'\"":
            j = i + 1
            while True:
                end = sql.find(ch, j)
                if end < 0:
                    return None
                if sql[end + 1 : end + 2] == ch:  # doubled quote: still inside
                    j = end + 2
                    continue
                break
            if ch == "'" and "\\" in sql[i:end]:
                return None  # E'' strings end differently; don't guess
            if ch == '"' and sql[i + 1 : end].replace('""', '"').lower() in _DENIED_NAMES:
                return None
            out.append(" '' " if ch == "'" else ' "q" ')
            i = end + 1
        elif ch == "$":
            return None  # dollar quoting or parameters
        elif not ch.isascii():
            return None  # lookalike letters fold to ASCII names
        else:
            out.append(ch)
            i += 1
    return "".join(out).lower()


def read_only_sql(text: object) -> bool:
    """True only for one clearly read-only statement (see the module's docstring)."""
    if not isinstance(text, str):
        return False
    code = _code(text)
    if code is None:
        return False
    code = code.strip()
    if code.endswith(";"):
        code = code[:-1].rstrip()
    if not code or ";" in code:
        return False
    words = _WORD.findall(code)
    if not words or words[0] not in ("select", "with") or not code.startswith(words[0]):
        return False
    if any(w in _WRITE_WORDS or w in _DENIED_NAMES for w in words):
        return False
    if re.search(r'"q"\s*\(', code):
        return False  # a quoted function name
    for dotted, name in _CALL.findall(code):
        if dotted or (name not in _PAREN_WORDS and name not in _FUNCTIONS):
            return False
    return True


# --- classify_sql: from Postgres's own parse tree -----------------------------------------

SqlKind = Literal["read", "insert", "upsert", "update", "destructive"]

DELETES = "Deletes rows."
STRUCTURE = "Changes the table's structure."
UNBOUNDED = "Updates rows without naming which ones."
PERMISSIONS = "Changes permissions."
UNCHECKED = "Zerolag couldn't fully check this query."

MAX_SQL_CHARS = 50_000

_PERMISSION_STMTS = frozenset(
    [
        "GrantStmt",
        "GrantRoleStmt",
        "AlterDefaultPrivilegesStmt",
        "CreateRoleStmt",
        "AlterRoleStmt",
        "AlterRoleSetStmt",
        "DropRoleStmt",
        "CreatePolicyStmt",
        "AlterPolicyStmt",
        "AlterOwnerStmt",
    ]
)
_STRUCTURE_PREFIXES = ("Create", "Alter", "Drop", "Rename", "Index", "Comment")


@dataclass(frozen=True)
class SqlCall:
    kind: SqlKind
    table: str | None = None  # "schema.name" for insert, upsert and update
    why: str = ""  # the reason shown on the card when destructive


def _destructive(why: str) -> SqlCall:
    return SqlCall("destructive", None, why)


def _walk(node: Any, top: bool = True) -> bool:
    """True when nothing below the top statement could write, lock, call an unknown function
    or reach a secret: nested statements are SELECTs only, functions are on the pure list and
    unqualified, operators unqualified, and no relation is a secret or system one."""
    if isinstance(node, list):
        return all(_walk(n, False) for n in node)
    if not isinstance(node, dict):
        return True
    for key, val in node.items():
        if key in ("lockingClause", "intoClause"):
            return False
        if key[:1].isupper() and key.endswith("Stmt") and key != "SelectStmt" and not top:
            return False
        if key == "FuncCall":
            names = [n.get("String", {}).get("sval") for n in val.get("funcname", [])]
            if len(names) != 1 or names[0] not in _FUNCTIONS:
                return False
        if key == "A_Expr" and len(val.get("name", [])) > 1:
            return False  # OPERATOR(schema.op)
        if key == "RangeVar" and not _relation_ok(val):
            return False
        if key == "returningList" and _qualified_ref(val):
            return False  # `t.f` there can call f(t), a function off the pure list
        if not _walk(val, False):
            return False
    return True


def _qualified_ref(node: Any) -> bool:
    if isinstance(node, list):
        return any(_qualified_ref(n) for n in node)
    if not isinstance(node, dict):
        return False
    ref = node.get("ColumnRef")
    if ref is not None and len(ref.get("fields", [])) > 1:
        return True
    return any(_qualified_ref(v) for v in node.values())


def _relation_ok(rv: dict) -> bool:
    if rv.get("catalogname"):
        return False
    schema, name = rv.get("schemaname"), rv.get("relname", "")
    if schema and (schema in _DENIED_WRITE_SCHEMAS or schema.startswith("pg_")):
        return False
    return name not in _DENIED_NAMES and not name.startswith("pg_")


def _table(rv: dict) -> str:
    return f"{rv.get('schemaname') or 'public'}.{rv.get('relname', '')}"


def _const(node: dict) -> bool:
    """A number or string constant: not a boolean (`active = true` names every active row)
    and not NULL."""
    if "TypeCast" in node:
        return _const(node["TypeCast"].get("arg", {}))
    c = node.get("A_Const")
    return c is not None and not c.get("isnull") and "boolval" not in c


def _pins(cond: dict) -> bool:
    """`column = constant` or `column IN (constants)`."""
    e = cond.get("A_Expr")
    if not e or [n.get("String", {}).get("sval") for n in e.get("name", [])] != ["="]:
        return False
    lhs, rhs = e.get("lexpr", {}), e.get("rexpr", {})
    if e.get("kind") == "AEXPR_OP":
        return ("ColumnRef" in lhs and _const(rhs)) or ("ColumnRef" in rhs and _const(lhs))
    if e.get("kind") == "AEXPR_IN":
        items = rhs.get("List", {}).get("items", [])
        return "ColumnRef" in lhs and bool(items) and all(_const(i) for i in items)
    return False


def _where_pins_rows(where: dict | None) -> bool:
    """A top-level AND chain (or a single condition) with at least one pinning condition;
    AND only narrows, so the other conditions may be anything."""
    if not where:
        return False
    b = where.get("BoolExpr")
    conds = b.get("args", []) if b and b.get("boolop") == "AND_EXPR" else [where]
    return any(_pins(c) for c in conds)


def classify_sql(text: object) -> SqlCall:
    """What one SQL call does (see the module's docstring). Never raises."""
    try:
        return _classify(text)
    except Exception:  # noqa: BLE001 - fail closed
        return _destructive(UNCHECKED)


def _classify(text: object) -> SqlCall:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_SQL_CHARS:
        return _destructive(UNCHECKED)
    try:
        stmts = pgparse.parse(text)
    except Exception:  # noqa: BLE001 - unparseable
        return _destructive(UNCHECKED)
    if len(stmts) != 1:
        return _destructive(UNCHECKED)
    ((kind, body),) = stmts[0]["stmt"].items()
    if kind == "SelectStmt":
        ok = read_only_sql(text) and _walk(stmts[0]["stmt"])
        return SqlCall("read") if ok else _destructive(UNCHECKED)
    if kind in ("InsertStmt", "UpdateStmt"):
        rv = body.get("relation", {})
        # Rules only ever name tables in `public`: other schemas may be Supabase's own.
        public = (rv.get("schemaname") or "public") == "public"
        if not public or not _relation_ok(rv) or not _walk(stmts[0]["stmt"]):
            return _destructive(UNCHECKED)
        if kind == "InsertStmt":
            conflict = body.get("onConflictClause", {}).get("action")
            return SqlCall("upsert" if conflict == "ONCONFLICT_UPDATE" else "insert", _table(rv))
        if body.get("fromClause") or not _where_pins_rows(body.get("whereClause")):
            return _destructive(UNBOUNDED)
        return SqlCall("update", _table(rv))
    if kind in ("DeleteStmt", "TruncateStmt"):
        return _destructive(DELETES)
    if kind in _PERMISSION_STMTS:
        return _destructive(PERMISSIONS)
    if kind.startswith(_STRUCTURE_PREFIXES):
        return _destructive(STRUCTURE)
    return _destructive(UNCHECKED)
