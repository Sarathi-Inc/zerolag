import json

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.models import SCHEMA, Base
from zerolag_ontology import create_ontology_tables


def make_engine(url: str | None = None) -> AsyncEngine:
    return create_async_engine(url or KnowledgeSettings().database_url)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


async def create_schema(engine: AsyncEngine) -> None:
    """Create the `knowledge` schema, the vector extension and all tables. Idempotent."""
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        await conn.run_sync(Base.metadata.create_all)
        # create_all never alters a table that exists: bring older eval databases up to date.
        await conn.execute(
            text(
                f"ALTER TABLE {SCHEMA}.knowledge_bases "
                "ADD COLUMN IF NOT EXISTS relevance_floor double precision"
            )
        )
        for ddl in _ADD_COLUMNS:
            await conn.execute(text(ddl))
    await create_ontology_tables(engine)


# Columns added after the first eval databases were built (create_all never alters a table).
_ADD_COLUMNS = (
    f"ALTER TABLE {SCHEMA}.chunks ADD COLUMN IF NOT EXISTS effective_date date",
    f"ALTER TABLE {SCHEMA}.chunks ADD COLUMN IF NOT EXISTS row_units jsonb",
    f"ALTER TABLE {SCHEMA}.documents ADD COLUMN IF NOT EXISTS effective_date date",
)


async def backfill_dates(engine: AsyncEngine) -> int:
    """Fills `effective_date` (chunks and documents) and `row_units` for chunks stored before
    those columns existed, from the stored text alone: no parsing, no model. A table chunk's rows
    all get the chunk's page (what citing the chunk did already); only newly ingested tables get
    true per-row pages. Returns the number of chunks updated."""
    from zerolag_knowledge.ingest.chunk import _plain_row_units
    from zerolag_knowledge.ingest.dates import MAX_DATED_CHUNKS, effective_date

    n = 0
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT id, text, unit_kind, page FROM {SCHEMA}.chunks "
                    "WHERE effective_date IS NULL AND row_units IS NULL"
                )
            )
        ).all()
        for r in rows:
            d = effective_date(r.text)
            units = _plain_row_units(r.text, r.page) if r.unit_kind == "page" and r.page else None
            if d is None and units is None:
                continue
            await conn.execute(
                text(
                    f"UPDATE {SCHEMA}.chunks SET effective_date = :d, "
                    "row_units = CAST(:u AS jsonb) WHERE id = :id"
                ),
                {"d": d, "u": None if units is None else json.dumps(units), "id": r.id},
            )
            n += 1
        await conn.execute(
            text(
                f"UPDATE {SCHEMA}.documents d SET effective_date = s.m FROM "
                f"(SELECT document_id, max(effective_date) AS m FROM {SCHEMA}.chunks "
                "GROUP BY document_id HAVING count(effective_date) BETWEEN 1 AND :cap) s "
                "WHERE s.document_id = d.id"
            ),
            {"cap": MAX_DATED_CHUNKS},
        )
    return n


DEV_DATABASE = "zerolag"


class EvalDatabaseError(Exception):
    """A plain sentence: the evals were pointed at the dev database."""


def check_eval_url(url: str) -> str:
    parsed = make_url(url)
    # asyncpg falls back to the user name when the URL names no database.
    if (parsed.database or parsed.username) == DEV_DATABASE:
        raise EvalDatabaseError(
            "The evals drop and rebuild tables, so they won't run on the dev database "
            f"({DEV_DATABASE}). Point ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL at "
            "zerolag_knowledge_eval instead."
        )
    return url


def eval_engine(url: str | None = None) -> AsyncEngine:
    """The engine every eval tool uses. Refuses the dev database."""
    return create_async_engine(check_eval_url(url or KnowledgeSettings().eval_database_url))


async def ensure_eval_database(url: str | None = None) -> None:
    """Creates the eval database when it is missing (the refusal above still applies)."""
    target = make_url(check_eval_url(url or KnowledgeSettings().eval_database_url))
    admin = create_async_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": target.database}
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{target.database}" TEMPLATE template0'))
    finally:
        await admin.dispose()
