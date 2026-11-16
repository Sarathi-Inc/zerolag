"""Index generations and embeddings: the data layer (#79)."""

import itertools
import os
import uuid

import asyncpg
import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.index import GenerationError, IncompleteGeneration, IndexStore
from platform_db.knowledge import Chunk, KnowledgeStore

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)
CHUNKER = "chunker-v1"
NOMIC = {"model": "nomic", "dimensions": 768, "chunker_version": CHUNKER}
BGE = {"model": "bge", "dimensions": 1024, "chunker_version": CHUNKER}
STEPS = ["queued", "scanning", "parsing", "chunking", "embedding", "indexing"]


@pytest_asyncio.fixture
async def stores():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    index, knowledge = IndexStore(db), KnowledgeStore(db)
    index.tenant = await db.create_tenant("Acme")
    yield index, knowledge
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def ready_source(knowledge, tenant, texts, pipeline=f"pipeline-v1+{CHUNKER}"):
    """A source whose version 1 is ready, with one chunk per text."""
    src = await knowledge.create_source(
        tenant, name="Doc", created_by="a", allowed_principals=["*"]
    )
    await knowledge.add_version(
        tenant, src.id, sha256=uuid.uuid4().hex * 2, size_bytes=1, pipeline_version=pipeline
    )
    for old, new in itertools.pairwise(STEPS):
        await knowledge.advance(tenant, src.id, 1, expected=[old], new=new)
    await knowledge.replace_chunks(
        tenant, src.id, 1, [Chunk(i, t, ("H",), None, 1) for i, t in enumerate(texts)]
    )
    await knowledge.mark_ready(tenant, src.id, 1)
    return src


def vec(dimensions, hot=0):
    v = [0.0] * dimensions
    v[hot] = 1.0
    return v


async def test_a_tenants_first_generation_is_created_active_once(stores):
    index, _ = stores
    first = await index.ensure_active(index.tenant, **NOMIC)
    again = await index.ensure_active(index.tenant, **BGE)  # there already is one
    assert first.status == "active" and again.id == first.id
    assert [g.id for g in await index.targets(index.tenant)] == [first.id]


async def test_only_one_generation_can_be_active(stores):
    index, _ = stores
    await index.ensure_active(index.tenant, **NOMIC)
    async with index.db.tenant(index.tenant) as conn:
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                "INSERT INTO index_generations (tenant_id, model, dimensions, chunker_version,"
                " status) VALUES (app_tenant(), 'x', 768, 'c', 'active')"
            )


async def test_unsupported_sizes_and_wrong_vectors_are_refused(stores):
    index, knowledge = stores
    with pytest.raises(ValueError, match="vector sizes"):
        await index.start_generation(
            index.tenant, model="x", dimensions=512, chunker_version=CHUNKER
        )
    gen = await index.ensure_active(index.tenant, **NOMIC)
    src = await ready_source(knowledge, index.tenant, ["a"])
    with pytest.raises(ValueError, match="768 dimensions"):
        await index.store_embeddings(index.tenant, gen, src.id, 1, [(0, vec(1024))])


async def test_missing_chunks_and_coverage_track_served_chunks(stores):
    index, knowledge = stores
    gen = await index.ensure_active(index.tenant, **NOMIC)
    src = await ready_source(knowledge, index.tenant, ["a", "b", "c"])
    await ready_source(knowledge, index.tenant, ["old chunker"], pipeline="pipeline-v1+chunker-v0")
    assert await index.coverage(index.tenant, gen) == (0, 3)
    await index.store_embeddings(index.tenant, gen, src.id, 1, [(0, vec(768))])
    missing = await index.missing_chunks(index.tenant, gen)
    assert [(m.chunk_index, m.text, m.heading_path) for m in missing] == [
        (1, "b", ("H",)),
        (2, "c", ("H",)),
    ]
    assert await index.coverage(index.tenant, gen) == (1, 3)


async def test_switching_generations_and_back(stores):
    index, knowledge = stores
    old = await index.ensure_active(index.tenant, **NOMIC)
    src = await ready_source(knowledge, index.tenant, ["a", "b"])
    new = await index.start_generation(index.tenant, **BGE)
    assert (await index.start_generation(index.tenant, **BGE)).id == new.id  # idempotent
    assert {g.id for g in await index.targets(index.tenant)} == {old.id, new.id}

    with pytest.raises(IncompleteGeneration, match="0 of 2"):
        await index.activate(index.tenant, new.id)
    await index.store_embeddings(index.tenant, new, src.id, 1, [(0, vec(1024)), (1, vec(1024, 1))])
    switched = await index.activate(index.tenant, new.id)
    assert switched.status == "active"
    assert (await index.get(index.tenant, old.id)).status == "retired"

    back = await index.activate(index.tenant, old.id, require_complete=False)  # rollback
    assert back.status == "active" and back.retired_at is None
    assert (await index.get(index.tenant, new.id)).status == "retired"


async def test_only_inactive_generations_can_be_dropped(stores):
    index, knowledge = stores
    active = await index.ensure_active(index.tenant, **NOMIC)
    src = await ready_source(knowledge, index.tenant, ["a"])
    building = await index.start_generation(index.tenant, **BGE)
    await index.store_embeddings(index.tenant, building, src.id, 1, [(0, vec(1024))])
    with pytest.raises(GenerationError):
        await index.drop(index.tenant, active.id)
    await index.drop(index.tenant, building.id)
    assert [g.id for g in await index.generations(index.tenant)] == [active.id]


async def test_replacing_chunks_removes_their_vectors(stores):
    index, knowledge = stores
    gen = await index.ensure_active(index.tenant, **NOMIC)
    src = await ready_source(knowledge, index.tenant, ["a", "b"])
    await index.store_embeddings(index.tenant, gen, src.id, 1, [(0, vec(768)), (1, vec(768))])
    await knowledge.replace_chunks(index.tenant, src.id, 1, [Chunk(0, "new", (), None, 1)])
    assert await index.coverage(index.tenant, gen) == (0, 1)
