"""The test suite's own database plumbing: one database per xdist worker, made when missing."""

from conftest import TEST_DB_URL, ensure_database, worker_db_url
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

PROBE_DB = "zerolag_test_ensure_probe"


def test_no_worker_keeps_the_url():
    base = "postgresql+asyncpg://u:p@h:5433/zerolag_test"
    assert worker_db_url(base, None) == base


def test_a_worker_gets_its_own_database():
    assert (
        worker_db_url("postgresql+asyncpg://u:p@h:5433/zerolag_test", "gw3")
        == "postgresql+asyncpg://u:p@h:5433/zerolag_test_gw3"
    )


async def _drop_probe() -> None:
    admin = create_async_engine(
        make_url(TEST_DB_URL).set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{PROBE_DB}" WITH (FORCE)'))
    finally:
        await admin.dispose()


async def test_ensure_database_creates_a_missing_one_with_vector():
    url = make_url(TEST_DB_URL).set(database=PROBE_DB).render_as_string(hide_password=False)
    await _drop_probe()
    try:
        await ensure_database(url)
        await ensure_database(url)  # a second call finds it and changes nothing
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                ext = await conn.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
        finally:
            await engine.dispose()
        assert ext == 1
    finally:
        await _drop_probe()
