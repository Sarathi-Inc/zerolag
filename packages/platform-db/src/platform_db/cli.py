"""`platform-db`: apply migrations, show their status, and check the schema snapshot.

    platform-db migrate              # apply pending migrations
    platform-db status               # applied and pending migrations
    platform-db snapshot --check     # fail if schema.snapshot is out of date
    platform-db snapshot --write     # regenerate schema.snapshot
    platform-db expire-memories      # delete memories past their retention (schedule it)

The database comes from `--dsn`, else `AGENT_BUILDER_DATABASE_URL`, else the
local stack (`deploy/compose`). Migrations run as the owner role (ADR 0007).
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import os
import sys

from .runner import MigrationError, migrate, status
from .snapshot import SNAPSHOT, build

LOCAL_DSN = "postgresql://platform:platform-local-only@127.0.0.1:5432/platform"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="platform-db", description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", default=os.environ.get("AGENT_BUILDER_DATABASE_URL", LOCAL_DSN))
    parser.add_argument("--schema", help="apply to this schema instead of public")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply pending migrations")
    commands.add_parser("status", help="list applied and pending migrations")
    expire = commands.add_parser("expire-memories", help="delete expired memories")
    expire.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    snap = commands.add_parser("snapshot", help="compare or regenerate schema.snapshot")
    mode = snap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail if the snapshot is stale")
    mode.add_argument("--write", action="store_true", help="regenerate the snapshot")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


async def _run(args: argparse.Namespace) -> int:
    if args.command == "migrate":
        done = await migrate(args.dsn, schema=args.schema)
        for migration in done:
            print(f"applied {migration.filename}")
        if not done:
            print("up to date")
        return 0
    if args.command == "status":
        done, pending = await status(args.dsn, schema=args.schema)
        for row in done:
            print(f"applied  {row.version:04d}_{row.name}  {row.applied_at:%Y-%m-%d %H:%M:%S}")
        for migration in pending:
            print(f"pending  {migration.filename}")
        return 0
    if args.command == "expire-memories":
        from .database import Database
        from .memory import MemoryStore

        db = await Database.connect(args.dsn, schema=args.schema, role=args.role, max_size=2)
        try:
            print(f"expired {await MemoryStore(db).expire()} memories")
        finally:
            await db.close()
        return 0
    current = await build(args.dsn)
    if args.write:
        SNAPSHOT.write_text(current, encoding="utf-8")
        print(f"wrote {SNAPSHOT}")
        return 0
    stored = SNAPSHOT.read_text(encoding="utf-8") if SNAPSHOT.exists() else ""
    if stored == current:
        print("schema.snapshot is up to date")
        return 0
    sys.stdout.writelines(
        difflib.unified_diff(
            stored.splitlines(keepends=True),
            current.splitlines(keepends=True),
            "schema.snapshot",
            "migrations",
        )
    )
    print("\nschema.snapshot is out of date: run `uv run platform-db snapshot --write`")
    return 1
