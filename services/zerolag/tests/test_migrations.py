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
