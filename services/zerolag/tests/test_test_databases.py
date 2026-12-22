"""The test suite's own database plumbing: one database per xdist worker, made when missing."""

from conftest import TEST_DB_URL, ensure_database, tables_to_empty, worker_db_url
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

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


# The next tests run in file order (one worker per file) and rely on each other's leftovers:
# each "_1" test writes and leaves rows; its "_2" test checks the per-test cleanup removed them.


async def _owner_project_build(engine) -> str:
    from zerolag.accounts.models import User
    from zerolag.builder.models import Project
    from zerolag.generate.models import Build

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        u = User(email="cleanup@example.invalid", password_hash="x")
        s.add(u)
        await s.flush()
        p = Project(owner_id=u.id, title="t", prompt="p")
        s.add(p)
        await s.flush()
        b = Build(project_id=p.id, owner_id=u.id, prd_version=1)
        s.add(b)
        await s.commit()
        return b.id


async def _add_build_file(engine, build_id: str) -> int:
    from zerolag.generate.models import BuildFile

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        f = BuildFile(build_id=build_id, path="a.txt", content="a")
        s.add(f)
        await s.commit()
        return f.id


async def test_empty_tables_are_left_alone(_engine):
    async with _engine.begin() as conn:
        # The tables that own a sequence (build_files.id, native_runs.seq, the task agents'
        # tables' ids), always listed.
        assert sorted(await tables_to_empty(conn)) == [
            '"build_files"',
            '"native_runs"',
            '"native_task_events"',
            '"native_task_notes"',
            '"native_task_turns"',
            '"native_tasks"',
            '"native_webhook_deliveries"',
        ]


async def test_a_written_table_is_listed(_engine):
    await _owner_project_build(_engine)
    async with _engine.begin() as conn:
        listed = await tables_to_empty(conn)
    assert {'"users"', '"projects"', '"builds"', '"build_files"'} <= set(listed)
    assert '"memory_events"' not in listed


async def test_a_written_table_is_emptied_1_leave_a_user(_engine):
    await _owner_project_build(_engine)


async def test_a_written_table_is_emptied_2_it_is_gone(_engine):
    async with _engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM users")) == 0


async def test_sequence_restarts_1_insert_build_files(_engine):
    build = await _owner_project_build(_engine)
    await _add_build_file(_engine, build)


async def test_sequence_restarts_2_ids_start_at_1(_engine):
    build = await _owner_project_build(_engine)
    assert await _add_build_file(_engine, build) == 1


def test_side_databases_are_unique_per_test_database():
    from conftest import side_db_name

    a = side_db_name("zerolag_dbos_test", "zerolag_test_gw0")
    b = side_db_name("zerolag_dbos_test", "zerolag_test_gw1")
    assert a != b
    assert a.startswith("zerolag_dbos_test_")
    assert side_db_name("zerolag_dbos_test", "zerolag_test_gw0") == a  # stable


def test_side_database_names_fit_postgres():
    from conftest import side_db_name

    longest = side_db_name("zerolag_dbos_test_memory_acceptance", "zerolag_test_0123456789ab_gw15")
    assert len(longest) <= 63
