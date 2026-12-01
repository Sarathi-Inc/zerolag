import os
from collections.abc import AsyncIterator

import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from zerolag_ontology import create_ontology_tables

DB_NAME = "zerolag_knowledge_test"
ADMIN_URL = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/postgres"
TEST_DB_URL = os.environ.get(
    "ZEROLAG_KNOWLEDGE_TEST_DATABASE_URL",
    f"postgresql+asyncpg://zerolag:zerolag@localhost:5432/{DB_NAME}",
)


@pytest_asyncio.fixture
async def odb() -> AsyncIterator[AsyncEngine]:
    admin = create_async_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        if not await conn.scalar(
            text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": DB_NAME}
        ):
            await conn.execute(text(f"CREATE DATABASE {DB_NAME} TEMPLATE template0"))
    await admin.dispose()
    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS knowledge.ontology_versions"))
    await create_ontology_tables(engine)
    yield engine
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS knowledge.ontology_versions"))
    await engine.dispose()
