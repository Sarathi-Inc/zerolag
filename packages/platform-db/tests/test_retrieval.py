"""Permission-filtered hybrid retrieval (#80, acceptance #28).

The core promise: a caller never gets a chunk of a document they can't read,
even when it's the best match, by vector or by keyword.
"""

import hashlib
import itertools
import math
import os
import re
import uuid

import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.index import IndexStore
from platform_db.knowledge import Chunk, KnowledgeStore
from platform_db.memory import MemoryStore
from platform_db.retrieval import KnowledgeRetriever, SearchResult

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)
CHUNKER = "chunker-v1"
PIPELINE = f"pipeline-v1+{CHUNKER}"
STEPS = ["queued", "scanning", "parsing", "chunking", "embedding", "indexing"]


def embed(text, dims=768):
    """Bag-of-words vectors: texts sharing words are close."""
    v = [0.0] * dims
    for w in re.findall(r"\w+", text.lower()):
        v[int.from_bytes(hashlib.sha256(w.encode()).digest()[:4], "big") % dims] += 1
    n = math.sqrt(sum(x * x for x in v)) or 1
    return [x / n for x in v]


class World:
    def __init__(self, db):
        self.db = db
        self.knowledge, self.index = KnowledgeStore(db), IndexStore(db)
        self.retriever = KnowledgeRetriever(db)

    async def setup(self):
        self.tenant = await self.db.create_tenant("Acme")
        self.other_tenant = await self.db.create_tenant("Globex")
        self.gen = await self.index.ensure_active(
            self.tenant, model="m", dimensions=768, chunker_version=CHUNKER
        )
        return self

    async def doc(self, texts, readers=("*",), tenant=None, ready=True, embed_it=True):
        tenant = tenant or self.tenant
        src = await self.knowledge.create_source(
            tenant, name=texts[0][:20], created_by="admin", allowed_principals=list(readers)
        )
        await self.version(src, texts, ready=ready, embed_it=embed_it)
        return src

    async def version(self, src, texts, *, ready=True, embed_it=True):
        tenant = src.tenant_id
        v, _ = await self.knowledge.add_version(
            tenant, src.id, sha256=uuid.uuid4().hex * 2, size_bytes=1, pipeline_version=PIPELINE
        )
        for old, new in itertools.pairwise(STEPS):
            await self.knowledge.advance(tenant, src.id, v.version, expected=[old], new=new)
        await self.knowledge.replace_chunks(
            tenant, src.id, v.version, [Chunk(i, t, ("Doc",), 1, 5) for i, t in enumerate(texts)]
        )
        if embed_it:
            gen = (
                self.gen
                if tenant == self.tenant
                else await self.index.ensure_active(
                    tenant, model="m", dimensions=768, chunker_version=CHUNKER
                )
            )
            await self.index.store_embeddings(
                tenant, gen, src.id, v.version, [(i, embed(t)) for i, t in enumerate(texts)]
            )
        if ready:
            await self.knowledge.mark_ready(tenant, src.id, v.version)
        return v

    async def search(self, query, principal="alice", vectors=True, **kw) -> SearchResult:
        return await self.retriever.search(
            kw.pop("tenant", self.tenant),
            principal_id=principal,
            query=query,
            query_vector=embed(query) if vectors else None,
            generation=self.gen if vectors else None,
            **kw,
        )


@pytest_asyncio.fixture
async def world():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    yield await World(db).setup()
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


def texts(result):
    return [h.text for h in result.hits]


# --- relevance ------------------------------------------------------------------------------


async def test_hybrid_search_finds_by_meaning_and_by_exact_terms(world):
    await world.doc(["Refunds are accepted within thirty days of purchase."])
    await world.doc(["Part number SKU-4471 ships separately."])
    await world.doc(["The office is closed on Sundays."])
    by_words = await world.search("refunds within thirty days")
    assert texts(by_words)[0].startswith("Refunds")
    exact = await world.search("SKU-4471", vectors=False)
    assert texts(exact) == ["Part number SKU-4471 ships separately."]
    assert exact.keyword_only


async def test_results_in_both_lists_rank_highest_and_carry_citations(world):
    src = await world.doc(["refund policy details", "refund", "policy"])
    result = await world.search("refund policy details", top_k=3)
    best = result.hits[0]
    assert best.text == "refund policy details"
    assert best.vector_rank == 1 and best.keyword_rank == 1
    assert best.citation == {
        "source_id": src.id,
        "source_key": None,
        "source_name": src.name,
        "version": 1,
        "chunk_index": 0,
        "page": 1,
    }
    assert result.citations[0] == best.citation


async def test_top_k_and_source_limits(world):
    a = await world.doc([f"refund note {i}" for i in range(10)])
    b = await world.doc(["refund elsewhere"])
    assert len((await world.search("refund note", top_k=3)).hits) == 3
    only_b = await world.search("refund", source_ids=[b.id], top_k=20)
    assert {h.source_id for h in only_b.hits} == {b.id}
    assert (await world.search("refund", source_ids=["no-such-key"])).hits == []
    assert a.id in {h.source_id for h in (await world.search("refund", top_k=20)).hits}


# --- permissions (acceptance #28) -------------------------------------------------------------


async def test_a_forbidden_document_is_never_returned_even_as_the_best_match(world):
    secret = "board minutes acquisition of initech approved"
    await world.doc([secret], readers=["ceo"])
    await world.doc(["The cafeteria menu changes weekly."])
    for vectors in (True, False):
        result = await world.search(secret, vectors=vectors, top_k=20)
        assert secret not in texts(result)
        assert result.dropped == 0  # filtered in the query, not just after it
    assert texts(await world.search(secret, principal="ceo"))[0] == secret


async def test_forbidden_near_duplicates_cant_crowd_out_permitted_results(world):
    """Forbidden chunks closer to the query than the permitted one, more than the candidate list."""
    for i in range(30):
        await world.doc([f"quarterly revenue forecast confidential {i}"], readers=["cfo"])
    await world.doc(["quarterly revenue forecast summary for everyone"])
    result = await world.search("quarterly revenue forecast confidential", candidates=5, top_k=5)
    assert texts(result) == ["quarterly revenue forecast summary for everyone"]


async def test_access_lists_name_principals_or_everyone(world):
    await world.doc(["alice and bob plan"], readers=["alice", "bob"])
    await world.doc(["shared plan"], readers=["*"])
    assert set(texts(await world.search("plan", principal="bob"))) == {
        "alice and bob plan",
        "shared plan",
    }
    assert texts(await world.search("plan", principal="carol")) == ["shared plan"]
    with pytest.raises(ValueError):
        await world.search("plan", principal="*")  # nobody is "everyone"


async def test_another_tenants_documents_are_never_returned(world):
    await world.doc(["globex secret formula"], tenant=world.other_tenant)
    assert texts(await world.search("globex secret formula", vectors=False)) == []
    assert texts(await world.search("globex secret formula", principal="alice")) == []


async def test_only_the_active_ready_version_is_served(world):
    src = await world.doc(["old pricing is ten dollars"])
    await world.version(src, ["new pricing is twelve dollars"], ready=False)  # still ingesting
    assert texts(await world.search("pricing dollars")) == ["old pricing is ten dollars"]
    v3 = await world.version(src, ["newest pricing is fifteen dollars"])
    assert v3.version == 3
    assert texts(await world.search("pricing dollars")) == ["newest pricing is fifteen dollars"]


async def test_sources_being_deleted_are_not_served(world):
    src = await world.doc(["to be removed"])
    async with world.db.tenant(world.tenant) as conn:
        await conn.execute(
            "UPDATE knowledge_sources SET status = 'deleting' WHERE id = $1::uuid", src.id
        )
    assert texts(await world.search("removed")) == []


async def test_the_second_check_drops_results_whose_access_changed(world):
    src = await world.doc(["project falcon timeline"])
    found = await world.search("project falcon")
    assert texts(found) == ["project falcon timeline"]
    await world.knowledge.set_access(world.tenant, src.id, ["someone-else"])
    rechecked = await world.retriever.authorize(world.tenant, "alice", found)
    assert rechecked.hits == [] and rechecked.dropped == 1


async def test_memory_is_a_separate_domain(world):
    await MemoryStore(world.db).write(
        world.tenant,
        principal_id="alice",
        agent_id="support",
        category="preferences",
        content="alice prefers the falcon project updates by email",
        allowed_categories=["preferences"],
        retention_days=30,
    )
    assert texts(await world.search("falcon project email")) == []


async def test_without_vectors_search_still_works_on_keywords(world):
    await world.doc(["invoice overdue reminder"], embed_it=False)
    result = await world.search("overdue invoice", vectors=False)
    assert texts(result) == ["invoice overdue reminder"] and result.keyword_only


async def test_sources_can_be_named_by_key(world):
    src = await world.knowledge.create_source(
        world.tenant,
        name="Handbook",
        created_by="admin",
        allowed_principals=["*"],
        key="employee-handbook",
    )
    await world.version(src, ["holiday allowance is twenty five days"])
    await world.doc(["holiday allowance elsewhere"])
    result = await world.search("holiday allowance", source_ids=["employee-handbook"])
    assert texts(result) == ["holiday allowance is twenty five days"]
    assert result.hits[0].citation["source_key"] == "employee-handbook"
