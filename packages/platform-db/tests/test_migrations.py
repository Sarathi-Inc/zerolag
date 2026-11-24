"""The migration runner (#74). Needs PostgreSQL in AGENT_BUILDER_DATABASE_URL (CI sets it)."""

import asyncio
import os
import uuid

import pytest
import pytest_asyncio

from platform_db import Migration, MigrationError, applied, connect, discover, migrate, status
from platform_db.snapshot import SNAPSHOT, build

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)

ONE = Migration(1, "things", "CREATE TABLE things (id integer PRIMARY KEY);")
TWO = Migration(2, "more", "ALTER TABLE things ADD COLUMN label text;")


@pytest_asyncio.fixture
async def schema():
    name = f"test_{uuid.uuid4().hex[:12]}"
    yield name
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')
    finally:
        await conn.close()


async def columns(schema, table):
    conn = await connect(DATABASE_URL, schema=schema)
    try:
        rows = await conn.fetch(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = $1 AND table_name = $2 ORDER BY ordinal_position",
            schema,
            table,
        )
    finally:
        await conn.close()
    return [r["column_name"] for r in rows]


# --- discovering files (no database needed) -----------------------------------------


def write(directory, files):
    for name, sql in files.items():
        (directory / name).write_text(sql)
    return directory


def test_the_shipped_migrations_are_valid():
    migrations = discover()
    assert migrations[0].filename == "0001_connector_operations.sql"
    assert [m.version for m in migrations] == list(range(1, len(migrations) + 1))


def test_discover_orders_by_version(tmp_path):
    write(tmp_path, {"0002_b.sql": "SELECT 2;", "0001_a.sql": "SELECT 1;", "notes.txt": "x"})
    assert [m.filename for m in discover(tmp_path)] == ["0001_a.sql", "0002_b.sql"]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"1_a.sql": "SELECT 1;"}, "NNNN_name"),
        ({"0001_Bad-Name.sql": "SELECT 1;"}, "NNNN_name"),
        ({"0001_a.sql": "SELECT 1;", "0001_b.sql": "SELECT 1;"}, "used twice"),
        ({"0001_a.sql": "SELECT 1;", "0003_c.sql": "SELECT 1;"}, "no gaps"),
        ({"0002_b.sql": "SELECT 1;"}, "no gaps"),
        ({"0001_a.sql": "  \n"}, "empty"),
    ],
)
def test_discover_rejects_bad_files(tmp_path, files, message):
    with pytest.raises(MigrationError, match=message):
        discover(write(tmp_path, files))


# --- applying -----------------------------------------------------------------------


@needs_db
async def test_applies_in_order_and_records_checksums(schema):
    done = await migrate(DATABASE_URL, schema=schema, migrations=[ONE, TWO])
    assert done == [ONE, TWO]
    assert await columns(schema, "things") == ["id", "label"]
    conn = await connect(DATABASE_URL, schema=schema)
    try:
        rows = await applied(conn)
    finally:
        await conn.close()
    assert [(r.version, r.name, r.checksum) for r in rows] == [
        (1, "things", ONE.checksum),
        (2, "more", TWO.checksum),
    ]


@needs_db
async def test_running_again_is_a_no_op(schema):
    await migrate(DATABASE_URL, schema=schema, migrations=[ONE])
    assert await migrate(DATABASE_URL, schema=schema, migrations=[ONE]) == []
    assert await migrate(DATABASE_URL, schema=schema, migrations=[ONE, TWO]) == [TWO]


@needs_db
async def test_an_edited_migration_is_refused(schema):
    await migrate(DATABASE_URL, schema=schema, migrations=[ONE])
    edited = Migration(1, "things", "CREATE TABLE things (id bigint PRIMARY KEY);")
    with pytest.raises(MigrationError, match="edited after it was applied"):
        await migrate(DATABASE_URL, schema=schema, migrations=[edited, TWO])
    assert await columns(schema, "things") == ["id"]  # TWO was not applied either


@needs_db
async def test_a_database_newer_than_the_code_is_refused(schema):
    await migrate(DATABASE_URL, schema=schema, migrations=[ONE, TWO])
    with pytest.raises(MigrationError, match="older than the database"):
        await migrate(DATABASE_URL, schema=schema, migrations=[ONE])
    with pytest.raises(MigrationError, match="older than the database"):
        await status(DATABASE_URL, schema=schema, migrations=[ONE])


@needs_db
async def test_a_failing_migration_leaves_nothing_behind(schema):
    broken = Migration(
        2, "broken", "ALTER TABLE things ADD COLUMN label text; SELECT * FROM missing_table;"
    )
    with pytest.raises(MigrationError, match=r"0002_broken\.sql failed"):
        await migrate(DATABASE_URL, schema=schema, migrations=[ONE, broken])
    assert await columns(schema, "things") == ["id"]  # the ALTER was rolled back
    done, pending = await status(DATABASE_URL, schema=schema, migrations=[ONE, TWO])
    assert [r.version for r in done] == [1]
    assert pending == [TWO]


@needs_db
async def test_concurrent_runners_apply_each_migration_once(schema):
    slow = Migration(1, "slow", "SELECT pg_sleep(0.3); CREATE TABLE things (id integer);")
    results = await asyncio.gather(
        *(migrate(DATABASE_URL, schema=schema, migrations=[slow]) for _ in range(3))
    )
    assert sorted(len(r) for r in results) == [0, 0, 1]


@needs_db
async def test_status_lists_applied_and_pending(schema):
    assert await status(DATABASE_URL, schema=schema, migrations=[ONE]) == ([], [ONE])
    await migrate(DATABASE_URL, schema=schema, migrations=[ONE])
    done, pending = await status(DATABASE_URL, schema=schema, migrations=[ONE, TWO])
    assert [r.version for r in done] == [1] and pending == [TWO]


# --- the shipped migrations ------------------------------------------------------------


@needs_db
async def test_shipped_migrations_apply_to_an_empty_database(schema):
    done = await migrate(DATABASE_URL, schema=schema)
    assert done == discover()
    assert "operation_id" in await columns(schema, "connector_operations")


@needs_db
async def test_schema_snapshot_is_up_to_date():
    stored = SNAPSHOT.read_text(encoding="utf-8")
    assert await build(DATABASE_URL) == stored, (
        "schema.snapshot is out of date: run `uv run platform-db snapshot --write`"
    )


async def test_wait_returns_once_nothing_is_pending(schema, capsys):
    """`platform-db wait` (#222): the apps' init containers wait for the migrations Job."""
    from platform_db.cli import _wait

    assert await _wait(DATABASE_URL, schema, timeout=0.1, interval=0.05) == 1  # all pending
    assert "pending migrations" in capsys.readouterr().out
    waiting = asyncio.create_task(_wait(DATABASE_URL, schema, timeout=30, interval=0.05))
    await asyncio.sleep(0.2)
    assert not waiting.done()
    await migrate(DATABASE_URL, schema=schema)  # the Job runs
    assert await asyncio.wait_for(waiting, 10) == 0
    assert "up to date" in capsys.readouterr().out


async def test_wait_gives_up_on_a_database_that_never_answers(capsys):
    from platform_db.cli import _wait

    nowhere = "postgresql://nobody:x@127.0.0.1:1/none"
    assert await _wait(nowhere, None, timeout=0.2, interval=0.05) == 1
    assert "waiting for the database" in capsys.readouterr().out
