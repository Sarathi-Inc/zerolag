from sqlalchemy import text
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
    await create_ontology_tables(engine)
