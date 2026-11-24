"""Embeddings and index generations (#79).

The pipeline tests need PostgreSQL (AGENT_BUILDER_DATABASE_URL). A real
OpenAI-compatible server (the stack's Ollama) is used when
AGENT_BUILDER_EMBEDDINGS_URL is set.
"""

import json
import math
import os
import threading
import uuid
from contextlib import asynccontextmanager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_worker.knowledge.activities import (
    Ingestion,
    KnowledgeActivities,
    build_knowledge_worker,
    reindex_id,
    start_reindex,
)
from agent_worker.knowledge.chunker import CHUNKER_VERSION
from agent_worker.knowledge.embeddings import (
    BGE_M3,
    NOMIC_EMBED_TEXT,
    EmbeddingsUnavailable,
    FakeEmbeddings,
    GenerationIndexer,
    ModelProfile,
    OpenAIEmbeddings,
    document_text,
)
from agent_worker.knowledge.parser import FakeParser
from agent_worker.knowledge.scanner import FakeScanner
from agent_worker.payloads import InMemoryObjectStore

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
EMBEDDINGS_URL = os.environ.get("AGENT_BUILDER_EMBEDDINGS_URL")
TINY = ModelProfile("tiny", 3, document_prefix="doc: ", query_prefix="q: ", batch_size=2)


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    )


# --- the client ---------------------------------------------------------------------------


@contextmanager
def fake_server(reply=None):
    """An OpenAI-compatible /v1/embeddings that answers in reverse order (as servers may)."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body))
            data = (
                reply(body)
                if reply
                else {
                    "data": [
                        {"index": i, "embedding": [float(len(t)), float(i), 1.0]}
                        for i, t in reversed(list(enumerate(body["input"])))
                    ]
                }
            )
            raw = json.dumps(data).encode()
            self.send_response(200 if "data" in data else 500)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()


async def test_documents_are_prefixed_batched_and_kept_in_order():
    with fake_server() as (url, seen):
        client = OpenAIEmbeddings(url, TINY, api_key="k")
        vectors = await client.embed_documents(["a", "bb", "ccc"])
        query = await client.embed_query("x")
    assert [v[0] for v in vectors] == [len("doc: a"), len("doc: bb"), len("doc: ccc")]
    assert query[0] == len("q: x")
    assert [(path, auth, body["model"], body["input"]) for path, auth, body in seen] == [
        ("/v1/embeddings", "Bearer k", "tiny", ["doc: a", "doc: bb"]),
        ("/v1/embeddings", "Bearer k", "tiny", ["doc: ccc"]),
        ("/v1/embeddings", "Bearer k", "tiny", ["q: x"]),
    ]


@pytest.mark.parametrize(
    "reply",
    [
        lambda body: {"error": "overloaded"},  # a 500
        lambda body: {"data": [{"index": 0, "embedding": [1.0, 2.0]}]},  # wrong size
        lambda body: {"data": []},  # too few
        lambda body: {"data": [{"index": 0}]},  # malformed
    ],
)
async def test_bad_answers_are_outages_not_vectors(reply):
    with fake_server(reply) as (url, _), pytest.raises(EmbeddingsUnavailable):
        await OpenAIEmbeddings(url, TINY).embed_documents(["a"])


async def test_an_unreachable_server_is_an_outage():
    with pytest.raises(EmbeddingsUnavailable):
        await OpenAIEmbeddings("http://127.0.0.1:1", TINY, timeout=2).embed_query("x")


@pytest.mark.skipif(not EMBEDDINGS_URL, reason="set AGENT_BUILDER_EMBEDDINGS_URL (e.g. Ollama)")
async def test_a_real_model_ranks_the_relevant_text_first():
    client = OpenAIEmbeddings(EMBEDDINGS_URL, NOMIC_EMBED_TEXT)
    docs = await client.embed_documents(
        ["Refunds are accepted within 30 days of purchase.", "Our office is closed on Sundays."]
    )
    query = await client.embed_query("How long do I have to return an item?")
    assert len(query) == 768
    assert cosine(query, docs[0]) > cosine(query, docs[1])


@pytest.mark.parametrize(
    "configured",
    [
        "http://ollama:11434",
        "http://ollama:11434/",
        "http://ollama:11434/v1",
        "http://ollama:11434/v1/",
    ],
)
def test_the_server_root_or_its_v1_url_both_work(configured):
    """#219: the stack set EMBEDDINGS_URL to .../v1, and every request 404ed."""
    from agent_worker.knowledge.embeddings import OpenAIEmbeddings

    assert OpenAIEmbeddings(configured).base_url == "http://ollama:11434"


def test_fake_embeddings_are_deterministic_and_meaningful():
    fake = FakeEmbeddings(TINY)
    assert fake._vector("refund policy") == fake._vector("refund policy")
    big = FakeEmbeddings(NOMIC_EMBED_TEXT)
    assert cosine(big._vector("refund within days"), big._vector("refund days")) > cosine(
        big._vector("refund within days"), big._vector("office closed sunday")
    )


def test_headings_give_chunks_their_context():
    assert (
        document_text("Within 30 days.", ("Policy", "Refunds"))
        == "Policy > Refunds\nWithin 30 days."
    )
    assert document_text("Plain", ()) == "Plain"


# --- generations through the pipeline ---------------------------------------------------------

needs_db = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


@asynccontextmanager
async def pipeline(env, models):
    from platform_db import Database, connect, migrate
    from platform_db.index import IndexStore
    from platform_db.knowledge import KnowledgeStore

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    knowledge, index, objects = KnowledgeStore(db), IndexStore(db), InMemoryObjectStore()
    indexer = GenerationIndexer(index, models, chunker_version=CHUNKER_VERSION)
    acts = KnowledgeActivities(
        store=knowledge,
        objects=objects,
        scanner=FakeScanner(),
        parser=FakeParser(),
        indexer=indexer,
        index=index,
    )
    queue = f"kq-{uuid.uuid4().hex[:8]}"
    tenant = await db.create_tenant("Acme")
    try:
        async with build_knowledge_worker(
            env.client, acts, task_queue=queue, max_cached_workflows=0
        ):
            yield {
                "ingestion": Ingestion(env.client, knowledge, objects, task_queue=queue),
                "knowledge": knowledge,
                "index": index,
                "tenant": tenant,
                "queue": queue,
            }
    finally:
        await db.close()
        conn = await connect(DATABASE_URL)
        try:
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        finally:
            await conn.close()


async def upload(env, p, text):
    src = await p["knowledge"].create_source(
        p["tenant"], name="Doc", created_by="alice", allowed_principals=["*"]
    )
    v = await p["ingestion"].upload(p["tenant"], src.id, text.encode())
    assert await env.client.get_workflow_handle(p["ingestion"].workflow_id(v)).result() == "ready"
    return src


HANDBOOK = "# Refunds\nRefunds within 30 days.\n## Exceptions\nGift cards are final.\n"


@needs_db
async def test_ingestion_embeds_into_the_tenants_first_generation(env):
    models = {NOMIC_EMBED_TEXT.name: FakeEmbeddings(NOMIC_EMBED_TEXT)}
    async with pipeline(env, models) as p:
        await upload(env, p, HANDBOOK)
        [gen] = await p["index"].generations(p["tenant"])
        assert (gen.model, gen.dimensions, gen.status) == (NOMIC_EMBED_TEXT.name, 768, "active")
        assert await p["index"].coverage(p["tenant"], gen) == (2, 2)


@needs_db
async def test_a_new_model_is_built_beside_the_old_one_then_switched_and_rolled_back(env):
    models = {
        NOMIC_EMBED_TEXT.name: FakeEmbeddings(NOMIC_EMBED_TEXT),
        BGE_M3.name: FakeEmbeddings(BGE_M3),
    }
    async with pipeline(env, models) as p:
        index, tenant = p["index"], p["tenant"]
        await upload(env, p, HANDBOOK)
        old = await index.active(tenant)
        new = await start_reindex(
            env.client,
            index,
            tenant,
            model=BGE_M3.name,
            dimensions=1024,
            activate=False,
            task_queue=p["queue"],
        )
        handle = env.client.get_workflow_handle(reindex_id(tenant, new.id))
        assert await handle.result() == "complete"
        assert await index.coverage(tenant, await index.get(tenant, new.id)) == (2, 2)
        assert (await index.active(tenant)).id == old.id  # built beside it; not switched yet

        # Uploads while a generation is building go into both.
        await upload(env, p, "# Shipping\nWe ship in two days.\n")
        for gen in (old, new):
            assert await index.coverage(tenant, await index.get(tenant, gen.id)) == (3, 3)

        await index.activate(tenant, new.id)
        assert (await index.active(tenant)).model == BGE_M3.name
        await index.activate(tenant, old.id)  # rollback is a pointer flip
        assert (await index.active(tenant)).id == old.id


@needs_db
async def test_reindex_can_switch_when_complete(env):
    models = {
        NOMIC_EMBED_TEXT.name: FakeEmbeddings(NOMIC_EMBED_TEXT),
        BGE_M3.name: FakeEmbeddings(BGE_M3, unavailable=2),  # an outage first: it waits
    }
    async with pipeline(env, models) as p:
        await upload(env, p, HANDBOOK)
        new = await start_reindex(
            env.client,
            p["index"],
            p["tenant"],
            model=BGE_M3.name,
            dimensions=1024,
            task_queue=p["queue"],
        )
        handle = env.client.get_workflow_handle(reindex_id(p["tenant"], new.id))
        assert await handle.result() == "active"
        assert (await p["index"].active(p["tenant"])).id == new.id


@needs_db
async def test_an_embedding_outage_holds_ingestion_until_it_recovers(env):
    models = {NOMIC_EMBED_TEXT.name: FakeEmbeddings(NOMIC_EMBED_TEXT, unavailable=2)}
    async with pipeline(env, models) as p:
        src = await upload(env, p, HANDBOOK)
        assert (await p["knowledge"].get_source(p["tenant"], src.id)).active_version == 1
