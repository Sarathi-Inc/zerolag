"""Level 6 memory, Task 1: the tables, the new columns and the settings."""

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from zerolag.accounts.models import User
from zerolag.assistant.models import (
    MESSAGE_KINDS,
    AssistantJob,
    AssistantMessage,
    AssistantThread,
)
from zerolag.config import Settings
from zerolag.memory.models import Memory, MemoryEvent, MemoryUse


def _user() -> User:
    return User(email="mem@example.com", password_hash="x")


def _memory(owner_id: str, **kw) -> Memory:
    base = {
        "owner_id": owner_id,
        "text": "Prefers short summaries",
        "kind": "preference",
        "applies_to": "always",
        "basis": "stated",
        "source_kind": "chat",
        "status": "active",
        "text_hash": "h" * 64,
    }
    return Memory(**(base | kw))


async def test_memory_tables_exist(_engine: AsyncEngine) -> None:
    async with _engine.connect() as conn:
        tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        cols = await conn.run_sync(
            lambda c: {
                t: {col["name"] for col in inspect(c).get_columns(t)}
                for t in ("memories", "memory_events", "memory_uses", "users")
            }
        )
        thread_cols = await conn.run_sync(
            lambda c: {col["name"] for col in inspect(c).get_columns("assistant_threads")}
        )
        job_cols = await conn.run_sync(
            lambda c: {col["name"] for col in inspect(c).get_columns("assistant_jobs")}
        )
    assert {"memories", "memory_events", "memory_uses"} <= tables
    assert {"embedding", "tsv", "text_hash", "locked", "removes_id", "replaces_id"} <= cols[
        "memories"
    ]
    assert "text" not in cols["memory_events"]
    assert {"memory_enabled", "memory_sensitive"} <= cols["users"]
    assert {"read_outside_data", "private"} <= thread_cols
    assert "read_outside_data" in job_cols

    sm = async_sessionmaker(_engine, expire_on_commit=False)
    async with sm() as s:
        user = _user()
        s.add(user)
        await s.flush()
        s.add(_memory(user.id))
        await s.commit()
        match = (
            await s.execute(
                text("SELECT count(*) FROM memories WHERE tsv @@ to_tsquery('english', 'summary')")
            )
        ).scalar()
    assert match == 1


async def test_memory_checks_and_event_has_no_text(_engine: AsyncEngine) -> None:
    sm = async_sessionmaker(_engine, expire_on_commit=False)
    async with sm() as s:
        user = _user()
        s.add(user)
        await s.flush()
        s.add(_memory(user.id, kind="bogus"))
        with pytest.raises(IntegrityError):
            await s.flush()
        await s.rollback()
    async with sm() as s:
        user = _user()
        s.add(user)
        await s.flush()
        m = _memory(user.id)
        s.add(m)
        await s.flush()
        s.add(MemoryEvent(owner_id=user.id, memory_id=m.id, event="saved", actor="owner"))
        s.add(MemoryUse(memory_id=m.id, job_id="asj_1", how="block"))
        await s.commit()
        assert m.scope == "personal"
        assert m.locked is False and m.sensitive is False


async def test_message_kind_memory_allowed(_engine: AsyncEngine) -> None:
    assert "memory" in MESSAGE_KINDS
    sm = async_sessionmaker(_engine, expire_on_commit=False)
    async with sm() as s:
        user = _user()
        s.add(user)
        await s.flush()
        thread = AssistantThread(owner_id=user.id)
        s.add(thread)
        await s.flush()
        s.add(AssistantMessage(thread_id=thread.id, role="assistant", kind="memory", body_json="x"))
        await s.commit()
        assert thread.read_outside_data is False and thread.private is False
    assert AssistantJob.read_outside_data.default.arg is False


async def test_user_memory_defaults(_engine: AsyncEngine) -> None:
    sm = async_sessionmaker(_engine, expire_on_commit=False)
    async with sm() as s:
        s.add(_user())
        await s.commit()
        u = (await s.execute(select(User))).scalar_one()
    assert u.memory_enabled is True
    assert u.memory_sensitive is False


def test_memory_settings_defaults() -> None:
    s = Settings(_env_file=None)
    assert (s.memory_fact_chars, s.memory_warn_count, s.memory_max_count) == (300, 400, 500)
    assert (s.memory_waiting_per_job, s.memory_block_chars, s.memory_search_max) == (10, 6000, 8)
    assert s.memory_dup_cosine == 0.95
    assert (s.memory_waiting_days, s.memory_closed_days, s.memory_use_window_days) == (14, 365, 90)
