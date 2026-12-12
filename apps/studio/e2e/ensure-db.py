"""Create the dedicated e2e databases if they are missing (idempotent): `zerolag_e2e`, or the
names given as arguments.

It is separate from `zerolag_test` on purpose: the pytest suite drops and
truncates that database, which would wipe accounts mid-run (and its schema is
built by create_all, not alembic).
"""
import asyncio
import sys

import asyncpg

NAMES = sys.argv[1:] or ["zerolag_e2e"]


async def main() -> None:
    conn = await asyncpg.connect("postgresql://zerolag:zerolag@localhost:5432/postgres")
    try:
        for name in NAMES:
            if not name.startswith("zerolag_e2e"):
                raise SystemExit(f"refusing to create {name}: e2e databases start with zerolag_e2e")
            if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
                await conn.execute(f'CREATE DATABASE "{name}"')
                print(f"created {name}", file=sys.stderr)
    finally:
        await conn.close()


asyncio.run(main())
