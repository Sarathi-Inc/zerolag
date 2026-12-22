import asyncio
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from conftest import TEST_DB_URL, side_db
from sqlalchemy import CheckConstraint, MetaData, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from zerolag.knowledge.models import KnowledgeServiceBase
from zerolag.orgs.access import readable_kb_ids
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


def test_0073_wikis_round_trip_keeps_owners_reading_their_collections() -> None:
    """Before 0073 a `wiki` share is refused; after it, a personal collection can be shared and
    grouped. Up and back down, every existing collection stays readable by its owner."""
    admin_url, url = _urls()
    asyncio.run(_recreate(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = url

    async def run(sql: str) -> list:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    async def readable(user_id: str) -> set[str]:
        engine = create_async_engine(url)
        async with engine.connect() as conn:
            out = set((await conn.execute(readable_kb_ids(user_id))).scalars())
        await engine.dispose()
        return out

    share = (
        "INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, level, "
        "created_by, created_at) VALUES ('s1', 'wiki', 'kb1', 'u1', 'organisation', 'org1', "
        "'use', 'u1', now())"
    )
    command.upgrade(cfg, "0072")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'u1@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO knowledge.knowledge_bases (id, account_id, name, level) "
            "VALUES ('kb1', 'u1', 'Notes', 'company')"
        )
    )
    with pytest.raises(DBAPIError, match="ck_shares_kind"):
        asyncio.run(run(share))

    command.upgrade(cfg, "0073")
    assert asyncio.run(readable("u1")) == {"kb1"}
    asyncio.run(run(share))
    asyncio.run(
        run(
            "INSERT INTO knowledge.ingest_jobs (id, account_id, kb_id, status, cost_usd, "
            "created_at, payer_id) VALUES ('j1', 'u1', 'kb1', 'queued', 0, now(), 'u1')"
        )
    )

    command.downgrade(cfg, "0072")
    assert asyncio.run(run("SELECT id FROM shares")) == []
    assert asyncio.run(run("SELECT id FROM knowledge.ingest_jobs")) == [("j1",)]
    assert asyncio.run(run("SELECT id FROM knowledge.knowledge_bases WHERE account_id = 'u1'")) == [
        ("kb1",)
    ]
    with pytest.raises(DBAPIError, match="ck_shares_kind"):
        asyncio.run(run(share))
    command.upgrade(cfg, "head")
    assert asyncio.run(readable("u1")) == {"kb1"}


def test_0074_wiki_shares_are_use_only_to_groups() -> None:
    """From 0074 a `wiki` share is for use with the organisation or a department only; an
    agent's co-editor share (person, edit) is still allowed. Down again, the rule goes."""
    admin_url, url = _urls()
    asyncio.run(_recreate(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = url

    async def run(sql: str) -> list:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    def share(sid: str, kind: str, audience: str, level: str) -> str:
        return (
            "INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, "
            f"level, created_by, created_at) VALUES ('{sid}', '{kind}', 't1', 'u1', "
            f"'{audience}', 'a1', '{level}', 'u1', now())"
        )

    command.upgrade(cfg, "0074")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'u1@x.io', 'x', now())"
        )
    )
    for sid, audience, level in (("s1", "person", "edit"), ("s2", "organisation", "edit")):
        with pytest.raises(DBAPIError, match="ck_shares_wiki_use"):
            asyncio.run(run(share(sid, "wiki", audience, level)))
    asyncio.run(run(share("s3", "wiki", "department", "use")))
    asyncio.run(run(share("s4", "agent", "person", "edit")))

    command.downgrade(cfg, "0073")
    asyncio.run(run(share("s5", "wiki", "organisation", "edit")))
    command.downgrade(cfg, "0072")  # 0073's downgrade removes every wiki share
    command.upgrade(cfg, "head")
    assert asyncio.run(run("SELECT id FROM shares ORDER BY id")) == [("s4",)]
