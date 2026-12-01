import asyncio

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.knowledge.models import (
    AgentConnection,
    DocumentSwitch,
    KnowledgeServiceBase,
)
from zerolag.knowledge.scope import carry_switches, delete_kb, ensure_agent_kb, scope_for_agent
from zerolag_knowledge.db import create_schema
from zerolag_knowledge.models import Document, KnowledgeBase


@pytest_asyncio.fixture
async def kdb(_engine: AsyncEngine):
    async with _engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))
    await create_schema(_engine)
    async with _engine.begin() as conn:
        await conn.run_sync(KnowledgeServiceBase.metadata.create_all)
        # Package tables get this index from migration 0011 only.
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX uq_knowledge_bases_agent ON knowledge.knowledge_bases "
                "(account_id, agent_id) WHERE level = 'agent'"
            )
        )
    yield async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))


def _doc(id: str, kb_id: str, **kw) -> Document:
    return Document(
        id=id,
        kb_id=kb_id,
        title=id,
        filename=f"{id}.txt",
        mime="text/plain",
        sha256=id,
        size=1,
        status=kw.pop("status", "indexed"),
        **kw,
    )


async def _setup(sm):
    """Owner u1 with agent a1, a company KB (c1: d_c1, d_c2) and an own KB (own: d_own).
    Owner u2 has a company KB (x1: d_x1)."""
    async with sm() as db:
        db.add_all([User(id="u1", email="a@x.io", password_hash="x")])
        db.add_all([User(id="u2", email="b@x.io", password_hash="x")])
        await db.flush()
        db.add(Project(id="a1", owner_id="u1", title="Bot", prompt="p"))
        await db.flush()
        db.add_all(
            [
                KnowledgeBase(id="c1", account_id="u1", name="Co", level="company"),
                KnowledgeBase(id="own", account_id="u1", name="Own", level="agent", agent_id="a1"),
                KnowledgeBase(id="x1", account_id="u2", name="Other", level="company"),
            ]
        )
        await db.flush()
        db.add_all(
            [
                _doc("d_c1", "c1"),
                _doc("d_c2", "c1"),
                _doc("d_own", "own"),
                _doc("d_x1", "x1"),
                _doc("d_failed", "c1", status="failed"),
            ]
        )
        await db.commit()


async def test_defaults_and_unconnected(kdb) -> None:
    await _setup(kdb)
    async with kdb() as db:
        # Own documents are in; a company KB is not until connected; failed documents never.
        assert (await scope_for_agent(db, "a1")).document_ids == {"d_own"}
        db.add(AgentConnection(agent_id="a1", kb_id="c1"))
        await db.commit()
        scope = await scope_for_agent(db, "a1")
        assert scope.document_ids == {"d_own", "d_c1", "d_c2"}


async def test_switch_off_and_on_changes_version(kdb) -> None:
    await _setup(kdb)
    async with kdb() as db:
        db.add(AgentConnection(agent_id="a1", kb_id="c1"))
        await db.commit()
        before = await scope_for_agent(db, "a1")
        db.add(DocumentSwitch(agent_id="a1", document_id="d_c2", enabled=False))
        await db.commit()
        after = await scope_for_agent(db, "a1")
        assert after.document_ids == {"d_own", "d_c1"}
        assert after.version != before.version
        sw = await db.get(DocumentSwitch, ("a1", "d_c2"))
        sw.enabled = True
        await db.commit()
        assert (await scope_for_agent(db, "a1")) == before


async def test_disconnected_and_deleted_kb(kdb) -> None:
    await _setup(kdb)
    async with kdb() as db:
        conn = AgentConnection(agent_id="a1", kb_id="c1")
        db.add(conn)
        await db.commit()
        v_on = (await scope_for_agent(db, "a1")).version
        conn.enabled = False
        await db.commit()
        off = await scope_for_agent(db, "a1")
        assert off.document_ids == {"d_own"} and off.version != v_on
        conn.enabled = True
        await db.commit()
        assert (await scope_for_agent(db, "a1")).version == v_on
        # The company KB is deleted: it drops out at once, the stale connection row is harmless.
        await db.execute(text("DELETE FROM knowledge.chunks WHERE kb_id = 'c1'"))
        await db.execute(text("DELETE FROM knowledge.documents WHERE kb_id = 'c1'"))
        await db.execute(text("DELETE FROM knowledge.knowledge_bases WHERE id = 'c1'"))
        await db.commit()
        assert (await scope_for_agent(db, "a1")).document_ids == {"d_own"}


async def test_other_accounts_documents_never_included(kdb) -> None:
    await _setup(kdb)
    async with kdb() as db:
        db.add_all(
            [
                AgentConnection(agent_id="a1", kb_id="x1"),  # another account's company KB
                DocumentSwitch(agent_id="a1", document_id="d_x1", enabled=True),
            ]
        )
        await db.commit()
        assert (await scope_for_agent(db, "a1")).document_ids == {"d_own"}
        # Someone else's agent KB claiming this agent id is not its own KB either.
        db.add(KnowledgeBase(id="evil", account_id="u2", name="E", level="agent", agent_id="a1"))
        await db.flush()
        db.add(_doc("d_evil", "evil"))
        await db.commit()
        assert (await scope_for_agent(db, "a1")).document_ids == {"d_own"}


async def test_unknown_agent_and_superseded(kdb) -> None:
    await _setup(kdb)
    async with kdb() as db:
        assert (await scope_for_agent(db, "nope")).document_ids == frozenset()
        doc = await db.get(Document, "d_own")
        doc.superseded_by = "d_new"
        await db.commit()
        assert (await scope_for_agent(db, "a1")).document_ids == frozenset()


async def test_ensure_agent_kb_creates_once(kdb) -> None:
    async with kdb() as db:
        db.add_all([User(id="u1", email="a@x.io", password_hash="x")])
        await db.flush()
        db.add(Project(id="a1", owner_id="u1", title="Bot", prompt="p"))
        await db.commit()
        kb = await ensure_agent_kb(db, "u1", "a1")
        again = await ensure_agent_kb(db, "u1", "a1")
        assert kb.id == again.id and kb.level == "agent" and kb.account_id == "u1"
        with pytest.raises(LookupError):
            await ensure_agent_kb(db, "u2", "a1")


async def test_switch_carries_to_a_new_version(kdb) -> None:
    await _setup(kdb)
    async with kdb() as db:
        db.add_all(
            [
                AgentConnection(agent_id="a1", kb_id="c1"),
                DocumentSwitch(agent_id="a1", document_id="d_c2", enabled=False),
            ]
        )
        await db.commit()
        # d_c2 is re-uploaded as d_c2_v2, superseding it.
        db.add(_doc("d_c2_v2", "c1"))
        old = await db.get(Document, "d_c2")
        old.superseded_by = "d_c2_v2"
        await db.flush()
        await carry_switches(db, "d_c2", "d_c2_v2")
        await db.commit()
        assert (await scope_for_agent(db, "a1")).document_ids == {"d_own", "d_c1"}


async def test_concurrent_agent_kb_creation_makes_one(kdb) -> None:
    async with kdb() as db:
        db.add(User(id="u1", email="a@x.io", password_hash="x"))
        await db.flush()
        db.add(Project(id="a1", owner_id="u1", title="Bot", prompt="p"))
        await db.commit()

    async def call() -> str:
        async with kdb() as db:
            kb = await ensure_agent_kb(db, "u1", "a1")
            await db.commit()
            return kb.id

    ids = await asyncio.gather(*[call() for _ in range(4)])
    assert len(set(ids)) == 1
    async with kdb() as db:
        n = await db.scalar(text("SELECT count(*) FROM knowledge.knowledge_bases"))
        assert n == 1


async def test_delete_kb_removes_it_from_scopes(kdb) -> None:
    await _setup(kdb)
    async with kdb() as db:
        db.add_all(
            [
                AgentConnection(agent_id="a1", kb_id="c1"),
                DocumentSwitch(agent_id="a1", document_id="d_c1", enabled=False),
            ]
        )
        await db.commit()
        await delete_kb(db, "c1", "u1")
        await db.commit()
        assert (await scope_for_agent(db, "a1")).document_ids == {"d_own"}
        for table in ("agent_connections", "document_switches"):
            assert await db.scalar(text(f"SELECT count(*) FROM knowledge.{table}")) == 0
        assert await db.get(Document, "d_c1") is None
        with pytest.raises(LookupError):
            await delete_kb(db, "x1", "u1")  # not this owner's
