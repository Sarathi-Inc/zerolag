import asyncio
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from conftest import TEST_DB_URL
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from zerolag.db import Base, import_all_models

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
MIGRATE_DB = "zerolag_migrate_test"


async def _recreate_database(admin_url: str) -> None:
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{MIGRATE_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{MIGRATE_DB}"'))
    await engine.dispose()


async def _diff(url: str) -> list:
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        diff = await conn.run_sync(
            lambda sync_conn: compare_metadata(MigrationContext.configure(sync_conn), Base.metadata)
        )
    await engine.dispose()
    return diff


def test_migrations_match_models() -> None:
    import_all_models()
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)

    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url
    command.upgrade(cfg, "head")

    assert asyncio.run(_diff(migrate_url)) == []


def test_0010_round_trip_and_defaults() -> None:
    import_all_models()
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)
    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url
    command.upgrade(cfg, "0009")

    async def run(sql: str):
        engine = create_async_engine(migrate_url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1','a@b.c','x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at) VALUES ('m1','u1','dev','t','h','p', now())"
        )
    )
    command.upgrade(cfg, "0010")
    rows = asyncio.run(run("SELECT max_tool_calls, long_running FROM model_tokens"))
    assert [tuple(r) for r in rows] == [(None, False)]
    command.downgrade(cfg, "0009")
    cols = asyncio.run(
        run("SELECT column_name FROM information_schema.columns WHERE table_name='model_tokens'")
    )
    assert "max_tool_calls" not in {r[0] for r in cols}
    assert "long_running" not in {r[0] for r in cols}


def test_connections_migration_downgrades_and_upgrades() -> None:
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)

    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url

    async def tables() -> set[str]:
        engine = create_async_engine(migrate_url)
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
            )
        await engine.dispose()
        return {r[0] for r in rows}

    wanted = {"connections", "agent_app_permissions", "app_calls"}
    command.upgrade(cfg, "head")
    assert wanted <= asyncio.run(tables())
    command.downgrade(cfg, "0015")
    assert not wanted & asyncio.run(tables())
    command.upgrade(cfg, "head")
    assert wanted <= asyncio.run(tables())


def test_approvals_migration_downgrades_and_upgrades() -> None:
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)

    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url

    async def run(sql: str) -> list:
        engine = create_async_engine(migrate_url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    tables_sql = "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
    wanted = {"approvals", "approval_items", "standing_permissions"}
    command.upgrade(cfg, "head")
    assert wanted <= {r[0] for r in asyncio.run(run(tables_sql))}
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1','a@b.c','x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at) VALUES ('m1','u1','dev','t','h','p', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO tool_events (id, owner_id, token_id, tool, status, cost_usd, "
            "latency_ms, created_at) VALUES ('t1','u1','m1','app_run','pending',0,0, now())"
        )
    )
    command.downgrade(cfg, "0016")
    assert not wanted & {r[0] for r in asyncio.run(run(tables_sql))}
    assert asyncio.run(run("SELECT status FROM tool_events"))[0][0] == "refused"
    command.upgrade(cfg, "head")
    assert wanted <= {r[0] for r in asyncio.run(run(tables_sql))}


def test_app_call_outcomes_migration_downgrades_and_upgrades() -> None:
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)

    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url

    async def run(sql: str) -> list:
        engine = create_async_engine(migrate_url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    command.upgrade(cfg, "head")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1','a@b.c','x', now())"
        )
    )
    for n, outcome in enumerate(("pending", "auto_approved")):
        asyncio.run(
            run(
                "INSERT INTO app_calls (id, owner_id, app, action, risk, outcome, duration_ms, "
                f"args_sha256, created_at) VALUES ('c{n}','u1','gmail','A','send','{outcome}',0,"
                "'h', now())"
            )
        )
    command.downgrade(cfg, "0017")
    rows = asyncio.run(run("SELECT id, outcome FROM app_calls ORDER BY id"))
    assert [tuple(r) for r in rows] == [("c0", "refused"), ("c1", "ok")]
    command.upgrade(cfg, "head")


def test_browser_migration_downgrades_and_upgrades() -> None:
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)
    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url

    async def run(sql: str) -> list:
        engine = create_async_engine(migrate_url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    tables = "SELECT tablename FROM pg_tables WHERE tablename LIKE 'browser_%'"
    command.upgrade(cfg, "head")
    assert {r[0] for r in asyncio.run(run(tables))} == {"browser_runs", "browser_profiles"}
    command.downgrade(cfg, "0019")
    assert asyncio.run(run(tables)) == []
    command.upgrade(cfg, "head")


def test_employees_migration_downgrades_and_upgrades() -> None:
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)
    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url

    async def run(sql: str) -> list:
        engine = create_async_engine(migrate_url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    tables = "SELECT tablename FROM pg_tables WHERE tablename LIKE 'employee%'"
    command.upgrade(cfg, "head")
    assert {r[0] for r in asyncio.run(run(tables))} == {
        "employees",
        "employee_routines",
        "employee_scan_pages",
    }
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at, timezone) "
            "VALUES ('u1', 'a@x.io', 'x', now(), 'Asia/Kolkata')"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at, long_running) VALUES ('t1', 'u1', 'employee', 'e', 'h', 'p', now(), "
            "false)"
        )
    )
    command.downgrade(cfg, "0025")
    assert asyncio.run(run(tables)) == []
    (row,) = asyncio.run(run("SELECT purpose, revoked_at FROM model_tokens"))
    assert row[0] == "dev" and row[1] is not None  # never a live API token
    command.upgrade(cfg, "head")
