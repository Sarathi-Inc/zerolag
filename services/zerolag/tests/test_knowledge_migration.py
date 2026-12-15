import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from conftest import TEST_DB_URL, side_db
from sqlalchemy import CheckConstraint, MetaData, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from zerolag.knowledge.models import KnowledgeServiceBase
from zerolag_knowledge.models import Base as KnowledgeBaseModels
from zerolag_ontology.versions import OntologyBase

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
MIGRATE_DB = side_db("zerolag_migrate_knowledge_test")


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
        types = {
            (r[0], r[1]): r[2].lower()
            for r in conn.execute(
                text(
                    "SELECT c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod) "
                    "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'knowledge' AND a.attnum > 0 AND NOT a.attisdropped "
                    "AND c.relkind = 'r'"
                )
            )
        }
        checks = {
            (r[0], r[1])
            for r in conn.execute(
                text(
                    "SELECT c.relname, k.conname FROM pg_constraint k "
                    "JOIN pg_class c ON c.oid = k.conrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'knowledge' AND k.contype = 'c'"
                )
            )
        }
        for t in insp.get_table_names(schema="knowledge"):
            out[t] = (
                {c["name"]: c["nullable"] for c in insp.get_columns(t, schema="knowledge")},
                {i["name"] for i in insp.get_indexes(t, schema="knowledge")},
                {c["name"]: types[(t, c["name"])] for c in insp.get_columns(t, schema="knowledge")},
                {n for (tn, n) in checks if tn == t},
            )
        return out

    async with engine.connect() as conn:
        state = await conn.run_sync(read)
    await engine.dispose()
    return state


_PG_NAMES = {
    "varchar": "character varying",
    "float": "double precision",
    "timestamp with time zone": "timestamp with time zone",
}


def _pg_type(column) -> str:
    compiled = column.type.compile(dialect=postgresql.dialect()).lower()
    base, sep, rest = compiled.partition("[")
    base, paren, size = base.partition("(")
    return _PG_NAMES.get(base.strip(), base.strip()) + (paren + size if paren else "") + sep + rest


def _expected() -> dict:
    merged = MetaData(schema="knowledge")
    for md in (KnowledgeBaseModels.metadata, OntologyBase.metadata, KnowledgeServiceBase.metadata):
        for table in md.tables.values():
            table.to_metadata(merged)
    return {
        t.name: (
            {c.name: c.nullable for c in t.columns},
            {i.name for i in t.indexes},
            {c.name: _pg_type(c) for c in t.columns},
            {c.name for c in t.constraints if isinstance(c, CheckConstraint) and c.name},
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
    for table, (cols, idx, types, checks) in expected.items():
        assert actual[table][0] == cols, table
        assert actual[table][2] == types, table
        assert checks <= actual[table][3], table
        # The database also holds each primary key's index; the declared ones must all exist.
        assert idx <= actual[table][1], table

    command.downgrade(cfg, "0010")
    assert asyncio.run(_schema_state(url)) == {}
    command.upgrade(cfg, "head")
    assert set(asyncio.run(_schema_state(url))) == set(expected)


def test_migration_sets_aside_a_schema_the_package_created() -> None:
    """The dev database got a `knowledge` schema from the package's own create_schema before
    migration 0011 existed. The migration renames it (never drops it) and carries on."""
    admin_url, url = _urls()
    asyncio.run(_recreate(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = url

    async def prepare() -> None:
        engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            await conn.execute(text("CREATE SCHEMA knowledge"))
            await conn.execute(text("CREATE TABLE knowledge.knowledge_bases (id text)"))
            await conn.execute(text("INSERT INTO knowledge.knowledge_bases VALUES ('keep-me')"))
        await engine.dispose()

    async def legacy() -> list[str]:
        engine = create_async_engine(url)
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT id FROM knowledge_legacy_20261202.knowledge_bases")
            )
            out = [r[0] for r in rows]
        await engine.dispose()
        return out

    asyncio.run(prepare())
    command.upgrade(cfg, "head")
    assert set(asyncio.run(_schema_state(url))) == set(_expected())
    assert asyncio.run(legacy()) == ["keep-me"]
    command.downgrade(cfg, "0010")  # leaves the set-aside schema alone
    assert asyncio.run(legacy()) == ["keep-me"]
