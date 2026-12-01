import os
from collections.abc import AsyncIterator

import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from zerolag_knowledge.db import create_schema
from zerolag_knowledge.models import KnowledgeBase

TEST_DB_URL = os.environ.get(
    "ZEROLAG_KNOWLEDGE_TEST_DATABASE_URL",
    "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_knowledge_test",
)
DB_NAME = make_url(TEST_DB_URL).database
ADMIN_URL = make_url(TEST_DB_URL).set(database="postgres")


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


@pytest_asyncio.fixture
async def gsession(kdb):
    """A session with kb1, kb2 (account a1) and kbx (account a2)."""
    maker = async_sessionmaker(kdb, expire_on_commit=False)
    async with maker() as s:
        s.add(KnowledgeBase(id="kb1", account_id="a1", name="Company", level="company"))
        s.add(KnowledgeBase(id="kb2", account_id="a1", name="Agent", level="agent"))
        s.add(KnowledgeBase(id="kbx", account_id="a2", name="Other", level="company"))
        await s.commit()
        yield s
