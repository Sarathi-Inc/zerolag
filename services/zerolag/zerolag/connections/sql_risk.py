"""Whether an SQL query is clearly read-only, so an app's SQL action may run as a read.

Conservative on purpose: anything unclear is not a read (it then waits for approval, as
before). A query is a read only when it is one statement that starts with SELECT or WITH,
holds no word that writes, locks or changes the session, names none of Supabase's secret
or login tables, and calls only functions from a list of common pure ones (a SELECT can call
a function that writes). Block comments are refused outright: Postgres nests them, and a
lexer that disagrees with it by one character can hide a second statement.
"""

import re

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
