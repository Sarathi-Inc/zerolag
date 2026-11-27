"""Create the dedicated e2e database if it is missing (idempotent).

It is separate from `zerolag_test` on purpose: the pytest suite drops and
truncates that database, which would wipe accounts mid-run (and its schema is
built by create_all, not alembic).
"""
import asyncio
import sys

import asyncpg

NAME = "zerolag_e2e"


async def main() -> None:
    conn = await asyncpg.connect("postgresql://zerolag:zerolag@localhost:5432/postgres")
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", NAME):
            await conn.execute(f'CREATE DATABASE "{NAME}"')
            print(f"created {NAME}", file=sys.stderr)
    finally:
        await conn.close()


asyncio.run(main())
