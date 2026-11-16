"""Agent memory, the data layer (#77, technical guide §12 memory rules)."""

import os
import uuid
from datetime import timedelta

import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.memory import CategoryNotAllowed, MemoryNotFound, MemoryStore

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)

POLICY = {"allowed_categories": ("preferences", "contacts"), "retention_days": 30}


@pytest_asyncio.fixture
async def store():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    store = MemoryStore(db)
    store.acme = await db.create_tenant("Acme")
    store.globex = await db.create_tenant("Globex")
    yield store
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def remember(store, content="prefers email over phone", **overrides):
    fields = {
        "principal_id": "alice",
        "agent_id": "support",
        "category": "preferences",
        "content": content,
        "execution_id": "exec_1",
        "node_id": "remember",
        "confidence": 0.9,
        **POLICY,
    } | overrides
    tenant = fields.pop("tenant", store.acme)
    return await store.write(tenant, **fields)


async def recall(store, tenant=None, **overrides):
    fields = {
        "principal_id": "alice",
        "agent_id": "support",
        "categories": ("preferences", "contacts"),
    } | overrides
    return await store.read(tenant or store.acme, **fields)


# --- writing ------------------------------------------------------------------------------


async def test_a_memory_keeps_its_scope_provenance_and_retention(store):
    m = await remember(store)
    assert (m.tenant_id, m.principal_id, m.agent_id, m.category) == (
        store.acme,
        "alice",
        "support",
        "preferences",
    )
    assert (m.source, m.execution_id, m.node_id, m.confidence) == (
        "agent",
        "exec_1",
        "remember",
        0.9,
    )
    assert m.status == "active"
    assert timedelta(days=29, hours=23) < m.expires_at - m.created_at <= timedelta(days=30)
    assert uuid.UUID(m.id).version == 7


async def test_only_policy_categories_can_be_written(store):
    with pytest.raises(CategoryNotAllowed):
        await remember(store, category="medical")
    with pytest.raises(CategoryNotAllowed):  # even a policy can't allow a malformed one
        await remember(store, category="Bad Category", allowed_categories=("Bad Category",))


@pytest.mark.parametrize("content", ["", "   ", "x" * 2001])
async def test_memories_are_facts_not_transcripts(store, content):
    with pytest.raises(ValueError):
        await remember(store, content=content)


async def test_a_retried_write_is_stored_once(store):
    first = await remember(store, operation_id="op_1")
    again = await remember(store, operation_id="op_1")
    assert again.id == first.id
    assert len(await store.list_memories(store.acme, principal_id="alice")) == 1


async def test_the_same_operation_id_in_two_tenants_is_two_memories(store):
    a = await remember(store, operation_id="op_1")
    b = await remember(store, operation_id="op_1", tenant=store.globex)
    assert a.id != b.id and b.tenant_id == store.globex


# --- reading ------------------------------------------------------------------------------


async def test_reads_are_scoped_to_tenant_principal_agent_and_category(store):
    mine = await remember(store)
    await remember(store, "bob's fact", principal_id="bob")
    await remember(store, "billing agent's fact", agent_id="billing")
    await remember(store, "a contact", category="contacts")
    await remember(store, "globex fact", tenant=store.globex)
    found = await recall(store, categories=("preferences",))
    assert [m.id for m in found] == [mine.id]
    assert await recall(store, tenant=store.globex, principal_id="bob") == []


async def test_reads_are_newest_first_and_bounded(store):
    for i in range(5):
        await remember(store, f"fact {i}")
    found = await recall(store, limit=3)
    assert [m.content for m in found] == ["fact 4", "fact 3", "fact 2"]
    assert await recall(store, categories=()) == []


async def test_pending_memories_are_not_used_until_confirmed(store):
    pending = await remember(store, "wire money to account 123", needs_confirmation=True)
    assert pending.status == "pending_confirmation"
    assert await recall(store) == []
    assert [m.id for m in await store.list_memories(store.acme, principal_id="alice")] == [
        pending.id
    ]
    await store.confirm(store.acme, principal_id="alice", memory_id=pending.id)
    assert [m.id for m in await recall(store)] == [pending.id]


async def test_expired_memories_are_not_read(store):
    m = await remember(store)
    await _age(store, m, days=31)
    assert await recall(store) == []


# --- the user's controls ------------------------------------------------------------------


async def test_a_user_can_correct_a_memory(store):
    m = await remember(store)
    fixed = await store.correct(
        store.acme, principal_id="alice", memory_id=m.id, content="prefers phone"
    )
    assert (fixed.content, fixed.source, fixed.confidence) == ("prefers phone", "user", 1.0)
    assert fixed.corrected_at is not None
    assert [x.content for x in await recall(store)] == ["prefers phone"]


async def test_a_user_can_delete_one_or_all_memories(store):
    one = await remember(store, "one")
    await remember(store, "two")
    await remember(store, "billing", agent_id="billing")
    await store.delete(store.acme, principal_id="alice", memory_id=one.id)
    assert [m.content for m in await recall(store)] == ["two"]
    assert await store.delete_all(store.acme, principal_id="alice", agent_id="support") == 1
    assert await store.delete_all(store.acme, principal_id="alice") == 1
    assert await store.list_memories(store.acme, principal_id="alice") == []


async def test_nobody_else_can_change_a_users_memories(store):
    m = await remember(store)
    for tenant, principal in [(store.acme, "bob"), (store.globex, "alice")]:
        with pytest.raises(MemoryNotFound):
            await store.correct(tenant, principal_id=principal, memory_id=m.id, content="x")
        with pytest.raises(MemoryNotFound):
            await store.confirm(tenant, principal_id=principal, memory_id=m.id)
        with pytest.raises(MemoryNotFound):
            await store.delete(tenant, principal_id=principal, memory_id=m.id)
    with pytest.raises(MemoryNotFound):
        await store.delete(store.acme, principal_id="alice", memory_id="not-a-uuid")
    assert [x.content for x in await recall(store)] == [m.content]


# --- expiry ---------------------------------------------------------------------------------


async def test_expiry_deletes_only_expired_memories_in_every_tenant(store):
    old_a = await remember(store, "old")
    old_b = await remember(store, "old globex", tenant=store.globex)
    await remember(store, "fresh")
    await _age(store, old_a, days=31)
    await _age(store, old_b, days=31)
    assert await store.expire(batch_size=1) == 2  # small batches: the loop must continue
    assert [m.content for m in await store.list_memories(store.acme, principal_id="alice")] == [
        "fresh"
    ]
    assert await store.list_memories(store.globex, principal_id="alice") == []
    assert await store.expire() == 0


async def test_the_tenant_directory_gives_ids_only(store):
    async with store.db.pool.acquire() as conn:
        ids = {str(t) for t in await conn.fetchval("SELECT array(SELECT list_tenant_ids())")}
        assert ids == {store.acme, store.globex}
        # the app still can't read other tenants' rows, nor bypass the function
        assert await conn.fetchval("SELECT count(*) FROM tenants") == 0


async def _age(store, memory, *, days):
    """Move a memory back in time (as if it had been written `days` ago)."""
    async with store.db.tenant(memory.tenant_id) as conn:
        await conn.execute(
            "UPDATE memories SET created_at = created_at - make_interval(days => $2),"
            " expires_at = expires_at - make_interval(days => $2) WHERE id = $1::uuid",
            memory.id,
            days,
        )
