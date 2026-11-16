"""A readable, deterministic description of the migrated schema (#74).

`schema.snapshot` (checked in next to this package) is what the migrations
produce on an empty database. CI rebuilds it and fails if it differs, so a
change to the schema is always visible in review as a diff of that file, and
nobody can change the database without a migration.

It lists tables (with their row-level security flags), columns, constraints,
indexes, policies and functions. Names are shown without their schema, so the
snapshot of a throwaway test schema matches that of `public`.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from .runner import migrate

SNAPSHOT = Path(__file__).resolve().parents[2] / "schema.snapshot"

TABLES = """
SELECT c.oid, c.relname, c.relrowsecurity, c.relforcerowsecurity,
       pg_get_userbyid(c.relowner) AS owner
FROM pg_class c
WHERE c.relnamespace = $1::regnamespace AND c.relkind IN ('r', 'p')
ORDER BY c.relname
"""
COLUMNS = """
SELECT a.attname, format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull,
       pg_get_expr(d.adbin, d.adrelid) AS default
FROM pg_attribute a
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attrelid = $1 AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attnum
"""
CONSTRAINTS = """
SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint WHERE conrelid = $1 AND contype <> 'n'  -- NOT NULL is shown on the column
ORDER BY conname
"""
INDEXES = """
SELECT i.relname, pg_get_indexdef(i.oid) AS definition
FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid
WHERE x.indrelid = $1 ORDER BY i.relname
"""
POLICIES = """
SELECT policyname, permissive, roles::text[] AS roles, cmd, qual, with_check
FROM pg_policies WHERE schemaname = $1 AND tablename = $2 ORDER BY policyname
"""
FUNCTIONS = """
SELECT p.oid, p.proname, pg_get_function_identity_arguments(p.oid) AS args,
       pg_get_userbyid(p.proowner) AS owner, p.proconfig,
       pg_get_function_result(p.oid) AS result, p.prosecdef,
       p.provolatile::text AS provolatile, p.prosrc
FROM pg_proc p
WHERE p.pronamespace = $1::regnamespace
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
ORDER BY p.proname, args
"""
GRANTS = """
SELECT pg_get_userbyid(g.grantee) AS grantee,
       string_agg(g.privilege_type, ', ' ORDER BY g.privilege_type) AS privileges
FROM pg_class c, aclexplode(c.relacl) g
WHERE c.oid = $1 AND g.grantee <> c.relowner
GROUP BY g.grantee ORDER BY 1
"""
FUNCTION_GRANTS = """
SELECT CASE WHEN g.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(g.grantee) END AS grantee
FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) g
WHERE p.oid = $1 AND g.grantee <> p.proowner ORDER BY 1
"""
VOLATILITY = {"i": "IMMUTABLE", "s": "STABLE", "v": "VOLATILE"}


async def describe(conn: Any) -> str:
    """Describe the schema that unqualified names resolve to on `conn`."""
    schema = await conn.fetchval("SELECT current_schema()")
    runner = await conn.fetchval("SELECT current_user")

    def role(name: str) -> str:  # the migration login differs between deployments
        return "(migration runner)" if name == runner else name

    def local(text: str | None) -> str | None:
        return None if text is None else text.replace(f"{schema}.", "")

    lines: list[str] = []
    for table in await conn.fetch(TABLES, schema):
        rls = []
        if table["relrowsecurity"]:
            rls.append("row level security")
        if table["relforcerowsecurity"]:
            rls.append("forced")
        lines.append(
            f"table {table['relname']} owner {role(table['owner'])}"
            + (f" ({', '.join(rls)})" if rls else "")
        )
        for grant in await conn.fetch(GRANTS, table["oid"]):
            lines.append(f"  grant {grant['privileges']} to {role(grant['grantee'])}")
        for col in await conn.fetch(COLUMNS, table["oid"]):
            line = f"  column {col['attname']} {col['type']}"
            if col["attnotnull"]:
                line += " not null"
            if col["default"] is not None:
                line += f" default {local(col['default'])}"
            lines.append(line)
        for con in await conn.fetch(CONSTRAINTS, table["oid"]):
            lines.append(f"  constraint {con['conname']} {local(con['definition'])}")
        for index in await conn.fetch(INDEXES, table["oid"]):
            lines.append(f"  index {local(index['definition'])}")
        for policy in await conn.fetch(POLICIES, schema, table["relname"]):
            lines.append(
                f"  policy {policy['policyname']} {policy['permissive'].lower()} "
                f"for {policy['cmd'].lower()} to {', '.join(policy['roles'])}"
            )
            if policy["qual"] is not None:
                lines.append(f"    using {local(policy['qual'])}")
            if policy["with_check"] is not None:
                lines.append(f"    with check {local(policy['with_check'])}")
        lines.append("")
    for fn in await conn.fetch(FUNCTIONS, schema):
        security = " security definer" if fn["prosecdef"] else ""
        lines.append(
            f"function {fn['proname']}({fn['args']}) returns {local(fn['result'])} "
            f"{VOLATILITY[fn['provolatile']]}{security} owner {role(fn['owner'])}"
        )
        for setting in fn["proconfig"] or []:
            name = setting.split("=", 1)[0]  # values may name the schema: show the name only
            lines.append(f"  set {name}")
        grantees = [g["grantee"] for g in await conn.fetch(FUNCTION_GRANTS, fn["oid"])]
        lines.append(f"  execute granted to {', '.join(grantees) or 'owner only'}")
        lines.extend(f"    {line.rstrip()}" for line in fn["prosrc"].strip().splitlines())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


async def build(dsn: str) -> str:
    """Apply every migration to a new, empty schema, describe it, and drop it."""
    from .runner import connect

    schema = f"snapshot_{uuid.uuid4().hex[:12]}"
    await migrate(dsn, schema=schema)
    conn = await connect(dsn, schema=schema)
    try:
        return await describe(conn)
    finally:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()
