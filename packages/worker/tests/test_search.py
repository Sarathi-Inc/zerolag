"""Knowledge search for agents: query embedding and fallback (#80)."""

import itertools
import os
import uuid

import pytest
import pytest_asyncio

from agent_worker.knowledge.embeddings import (
    NOMIC_EMBED_TEXT,
    FakeEmbeddings,
    GenerationIndexer,
)
from agent_worker.knowledge.search import KnowledgeSearch

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
CHUNKER = "chunker-v1"
STEPS = ["queued", "scanning", "parsing", "chunking", "embedding", "indexing"]


@pytest_asyncio.fixture
async def setup():
    from platform_db import Database, connect, migrate
    from platform_db.index import IndexStore
    from platform_db.knowledge import Chunk, KnowledgeStore
    from platform_db.retrieval import KnowledgeRetriever

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    knowledge, index = KnowledgeStore(db), IndexStore(db)
    embeddings = FakeEmbeddings(NOMIC_EMBED_TEXT)
    indexer = GenerationIndexer(index, {NOMIC_EMBED_TEXT.name: embeddings}, chunker_version=CHUNKER)
    tenant = await db.create_tenant("Acme")

    async def add(texts, readers=("*",)):
        src = await knowledge.create_source(
            tenant, name="Doc", created_by="a", allowed_principals=list(readers)
        )
        await knowledge.add_version(
            tenant,
            src.id,
            sha256=uuid.uuid4().hex * 2,
            size_bytes=1,
            pipeline_version=f"pipeline-v1+{CHUNKER}",
        )
        for old, new in itertools.pairwise(STEPS):
            await knowledge.advance(tenant, src.id, 1, expected=[old], new=new)
        chunks = [Chunk(i, t, (), None, 1) for i, t in enumerate(texts)]
        await knowledge.replace_chunks(tenant, src.id, 1, chunks)
        await indexer.index_version(tenant, src.id, 1, chunks)
        await knowledge.mark_ready(tenant, src.id, 1)
        return src

    search = KnowledgeSearch(KnowledgeRetriever(db), index, {NOMIC_EMBED_TEXT.name: embeddings})
    yield {"search": search, "add": add, "tenant": tenant, "embeddings": embeddings}
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def test_queries_use_the_active_generations_model(setup):
    await setup["add"](["refunds within thirty days", "office hours on weekdays"])
    result = await setup["search"].search(
        setup["tenant"], principal_id="alice", query="thirty days refunds"
    )
    assert not result.keyword_only
    assert result.hits[0].text == "refunds within thirty days"
    assert result.hits[0].vector_rank == 1


async def test_an_embedding_outage_falls_back_to_keywords(setup):
    await setup["add"](["refunds within thirty days"])

    async def down(text):
        from agent_worker.knowledge.embeddings import EmbeddingsUnavailable

        raise EmbeddingsUnavailable("down")

    setup["embeddings"].embed_query = down
    result = await setup["search"].search(setup["tenant"], principal_id="alice", query="refunds")
    assert result.keyword_only
    assert [h.text for h in result.hits] == ["refunds within thirty days"]


async def test_permissions_hold_through_the_search_service(setup):
    await setup["add"](["executive compensation plan"], readers=["ceo"])
    result = await setup["search"].search(
        setup["tenant"], principal_id="alice", query="executive compensation plan"
    )
    assert result.hits == [] and result.dropped == 0


async def test_a_tenant_without_knowledge_gets_nothing(setup):
    result = await setup["search"].search(setup["tenant"], principal_id="alice", query="anything")
    assert result.hits == [] and result.keyword_only
