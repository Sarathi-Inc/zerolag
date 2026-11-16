"""Apply the platform database's versioned SQL migrations (ADR 0007 §5, #74).

* Migrations are `migrations/NNNN_name.sql`, numbered from 0001 with no gaps.
* Each file runs in its own transaction, together with its row in
  `schema_migrations` (version, name, SHA-256 checksum), so a file is either
  fully applied and recorded, or not at all.
* **Forward-only.** There are no down migrations. A breaking change is split into
  expand → migrate → contract across releases (see the package README).
* **Applied files are immutable.** If an applied file's checksum has changed, or
  the database has a version this code doesn't know, the runner refuses to run.
* A session advisory lock serialises runners, so two deploys starting at once
  apply each migration exactly once.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

MIGRATIONS = Path(__file__).parent / "migrations"
FILENAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")
SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
LOCK_KEY = 0x61676E745F6D6967  # "agnt_mig": one runner at a time per database

BOOKKEEPING = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    integer     PRIMARY KEY,
    name       text        NOT NULL,
    checksum   text        NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


class MigrationError(Exception):
    """The migrations on disk and in the database disagree, or a file is invalid."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()

    @property
    def filename(self) -> str:
        return f"{self.version:04d}_{self.name}.sql"


@dataclass(frozen=True)
class Applied:
    version: int
    name: str
    checksum: str
    applied_at: datetime


def discover(directory: Path = MIGRATIONS) -> list[Migration]:
    """The migrations in `directory`, in order. Raises MigrationError on bad files."""
    found: dict[int, Migration] = {}
    for path in sorted(directory.glob("*.sql")):
        match = FILENAME.match(path.name)
        if match is None:
            raise MigrationError(f"{path.name}: migration files are named NNNN_name.sql")
        version = int(match.group(1))
        if version in found:
            raise MigrationError(f"{path.name}: version {version:04d} is used twice")
        sql = path.read_text(encoding="utf-8")
        if not sql.strip():
            raise MigrationError(f"{path.name}: the file is empty")
        found[version] = Migration(version, match.group(2), sql)
    expected = list(range(1, len(found) + 1))
    if sorted(found) != expected:
        missing = sorted(set(expected) - set(found))
        raise MigrationError(
            f"migration versions must start at 0001 with no gaps (missing {missing})"
        )
    return [found[v] for v in expected]


def check_schema_name(schema: str) -> str:
    if not SCHEMA_NAME.match(schema):
        raise ValueError(f"invalid schema name {schema!r}")
    return schema


async def connect(dsn: str, *, schema: str | None = None) -> Any:
    """A connection whose unqualified names resolve in `schema` (created if needed).

    `schema` isolates a test run or an environment; the default is `public`.
    """
    import asyncpg

    conn = await asyncpg.connect(dsn)
    try:
        await use_schema(conn, schema)
    except BaseException:
        await conn.close()
        raise
    return conn


def search_path(schema: str | None) -> str:
    """The schema's own objects first, then shared extensions such as pgvector.

    Extensions live in their own schema, which holds no tables, so nothing of
    one schema can resolve into another (migration 0006).
    """
    return f'"{check_schema_name(schema or "public")}", extensions'


async def use_schema(conn: Any, schema: str | None) -> None:
    if schema is not None:
        await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{check_schema_name(schema)}"')
    await conn.execute(f"SET search_path TO {search_path(schema)}")


async def applied(conn: Any) -> list[Applied]:
    """What the database has applied, oldest first (empty for a new database)."""
    exists = await conn.fetchval("SELECT to_regclass('schema_migrations') IS NOT NULL")
    if not exists:
        return []
    rows = await conn.fetch(
        "SELECT version, name, checksum, applied_at FROM schema_migrations ORDER BY version"
    )
    return [Applied(**dict(row)) for row in rows]


def verify(done: Sequence[Applied], migrations: Sequence[Migration]) -> list[Migration]:
    """Check applied migrations against the files; return the ones still to apply."""
    by_version = {m.version: m for m in migrations}
    for row in done:
        migration = by_version.get(row.version)
        if migration is None:
            raise MigrationError(
                f"the database has migration {row.version:04d}_{row.name}, which this code "
                "doesn't have: it is older than the database"
            )
        if migration.checksum != row.checksum:
            raise MigrationError(
                f"{migration.filename} was edited after it was applied. Applied migrations "
                "are immutable: add a new migration instead"
            )
    versions = {row.version for row in done}
    return [m for m in migrations if m.version not in versions]


async def migrate(
    dsn: str,
    *,
    schema: str | None = None,
    migrations: Sequence[Migration] | None = None,
) -> list[Migration]:
    """Apply pending migrations; return the ones applied (empty if up to date)."""
    migrations = discover() if migrations is None else list(migrations)
    conn = await connect(dsn)
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", LOCK_KEY)
        try:
            await use_schema(conn, schema)  # under the lock: concurrent CREATE SCHEMA collides
            await conn.execute(BOOKKEEPING)
            pending = verify(await applied(conn), migrations)
            for migration in pending:
                try:
                    async with conn.transaction():
                        await conn.execute(migration.sql)
                        await conn.execute(
                            "INSERT INTO schema_migrations (version, name, checksum)"
                            " VALUES ($1, $2, $3)",
                            migration.version,
                            migration.name,
                            migration.checksum,
                        )
                except MigrationError:
                    raise
                except Exception as exc:
                    raise MigrationError(f"{migration.filename} failed: {exc}") from exc
            return pending
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", LOCK_KEY)
    finally:
        await conn.close()


async def status(
    dsn: str, *, schema: str | None = None, migrations: Sequence[Migration] | None = None
) -> tuple[list[Applied], list[Migration]]:
    """Applied migrations and pending ones. Raises MigrationError if they disagree."""
    migrations = discover() if migrations is None else list(migrations)
    conn = await connect(dsn, schema=schema)
    try:
        done = await applied(conn)
        return done, verify(done, migrations)
    finally:
        await conn.close()
