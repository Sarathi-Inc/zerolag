import os
from collections.abc import AsyncIterator

import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from zerolag_knowledge.db import create_schema

DB_NAME = "zerolag_knowledge_test"
ADMIN_URL = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/postgres"
TEST_DB_URL = os.environ.get(
    "ZEROLAG_KNOWLEDGE_TEST_DATABASE_URL",
    f"postgresql+asyncpg://zerolag:zerolag@localhost:5432/{DB_NAME}",
)


async def _ensure_database() -> None:
    admin = create_async_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": DB_NAME}
            )
            if not exists:
                await conn.execute(text(f"CREATE DATABASE {DB_NAME} TEMPLATE template0"))
    finally:
        await admin.dispose()


@pytest_asyncio.fixture
async def kdb() -> AsyncIterator[AsyncEngine]:
    """A fresh `knowledge` schema in zerolag_knowledge_test, dropped afterwards."""
    await _ensure_database()
    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))
    await create_schema(engine)
    yield engine
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))
    await engine.dispose()
