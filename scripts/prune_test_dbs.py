"""Drop test databases on the throwaway test Postgres (localhost:5433) that belong to work
trees that no longer exist, with their side databases. Run by `scripts/check`.

Usage: prune_test_dbs.py <tree id> [<tree id> ...]   (the ids of every work tree that still exists)

Only names `zerolag_test_<10 hex>` and `zerolag_test_<10 hex>_gw<N>` count as test databases,
and one is dropped only when its tree id isn't listed and nobody is connected to it. Each one's
side databases (`<name>_<sha1(test db)[:8]>`, see tests/conftest.py `side_db_name`) go with it.
Never touches the dev Postgres or any other database. "Stale" means "not a work tree of this
checkout": an idle test database of another clone of the repo is dropped too, and that clone just
recreates it on its next run.
"""

import asyncio
import hashlib
import re
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

ADMIN_URL = "postgresql+asyncpg://zerolag:zerolag@localhost:5433/postgres"
TEST_DB = re.compile(r"^zerolag_test_([0-9a-f]{10})(_gw\d+)?$")


def _suffix(test_db: str) -> str:
    return "_" + hashlib.sha1(test_db.encode()).hexdigest()[:8]


async def prune(live_ids: set[str]) -> list[str]:
    engine = create_async_engine(
        ADMIN_URL, isolation_level="AUTOCOMMIT", connect_args={"timeout": 5}
    )
    dropped: list[str] = []
    try:
        async with engine.connect() as conn:
            names = list(await conn.scalars(text("SELECT datname FROM pg_database")))
            busy = set(
                await conn.scalars(
                    text("SELECT DISTINCT datname FROM pg_stat_activity WHERE datname IS NOT NULL")
                )
            )
            stale = [n for n in names if (m := TEST_DB.match(n)) and m.group(1) not in live_ids]
            for test_db in stale:
                if test_db in busy:
                    continue
                suffix = _suffix(test_db)
                sides = [n for n in names if n.endswith(suffix) and n != test_db]
                if any(s in busy for s in sides):
                    continue
                for name in [*sides, test_db]:
                    try:  # someone may have connected since the check: skip it, go on
                        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
                    except SQLAlchemyError:
                        continue
                    dropped.append(name)
    finally:
        await engine.dispose()
    return dropped


if __name__ == "__main__":
    ids = {a for a in sys.argv[1:] if re.fullmatch(r"[0-9a-f]{10}", a)}
    if not ids:
        sys.exit("Give the ids of the work trees that still exist.")
    gone = asyncio.run(prune(ids))
    if gone:
        print(f"Dropped {len(gone)} test databases left by removed work trees.")
