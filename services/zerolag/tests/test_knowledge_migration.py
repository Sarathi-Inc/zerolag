import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from conftest import TEST_DB_URL
from sqlalchemy import MetaData, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from zerolag.knowledge.models import KnowledgeServiceBase
from zerolag_knowledge.models import Base as KnowledgeBaseModels
from zerolag_ontology.versions import OntologyBase

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
MIGRATE_DB = "zerolag_migrate_knowledge_test"


def _urls() -> tuple[str, str]:
    base = make_url(TEST_DB_URL)
    return (
        base.set(database="postgres").render_as_string(hide_password=False),
        base.set(database=MIGRATE_DB).render_as_string(hide_password=False),
    )


async def _recreate(admin_url: str) -> None:
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{MIGRATE_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{MIGRATE_DB}"'))
    await engine.dispose()


async def _schema_state(url: str) -> dict:
    engine = create_async_engine(url)

    def read(conn):
        insp = inspect(conn)
        out = {}
        for t in insp.get_table_names(schema="knowledge"):
            out[t] = (
                {c["name"]: c["nullable"] for c in insp.get_columns(t, schema="knowledge")},
                {i["name"] for i in insp.get_indexes(t, schema="knowledge")},
            )
        return out

    async with engine.connect() as conn:
        state = await conn.run_sync(read)
    await engine.dispose()
    return state


def _expected() -> dict:
    merged = MetaData(schema="knowledge")
    for md in (KnowledgeBaseModels.metadata, OntologyBase.metadata, KnowledgeServiceBase.metadata):
        for table in md.tables.values():
            table.to_metadata(merged)
    return {
        t.name: (
            {c.name: c.nullable for c in t.columns},
            {i.name for i in t.indexes},
        )
        for t in merged.tables.values()
    }


def test_knowledge_migration_matches_package_metadata_and_round_trips() -> None:
    admin_url, url = _urls()
    asyncio.run(_recreate(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = url

    command.upgrade(cfg, "head")
    actual = asyncio.run(_schema_state(url))
    expected = _expected()
    assert set(actual) == set(expected)
    for table, (cols, idx) in expected.items():
        assert actual[table][0] == cols, table
        # The database also holds each primary key's index; the declared ones must all exist.
        assert idx <= actual[table][1], table

    command.downgrade(cfg, "0010")
    assert asyncio.run(_schema_state(url)) == {}
    command.upgrade(cfg, "head")
    assert set(asyncio.run(_schema_state(url))) == set(expected)
