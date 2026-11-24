"""Recalling memories by meaning (#220): filtered first, then ranked; a correction or a
new model is embedded at the next recall; and without an embedding server, the newest
come back, marked as such. With AGENT_BUILDER_EMBEDDINGS_URL (Ollama), a real model too.
"""

import os
import uuid

import pytest
import pytest_asyncio

from agent_engine import ConnectorCall
from agent_worker.knowledge.embeddings import (
    NOMIC_EMBED_TEXT,
    FakeEmbeddings,
    ModelProfile,
    OpenAIEmbeddings,
)
from agent_worker.platform_actions import PlatformActions

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
EMBEDDINGS_URL = os.environ.get("AGENT_BUILDER_EMBEDDINGS_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
POLICY = {
    "agent_id": "helper",
    "memory": {
        "access": "read_write",
        "categories": ["preference", "account"],
        "retention_days": 30,
        "max_records_per_retrieval": 5,
    },
}


@pytest_asyncio.fixture
async def mem():
    from platform_db import Database, connect, migrate
    from platform_db.memory import MemoryStore

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    store = MemoryStore(db)
    yield {"db": db, "store": store, "tenant": await db.create_tenant("Acme"),
           "globex": await db.create_tenant("Globex")}  # fmt: skip
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


def call(mem, action, data, *, principal="alice", tenant=None, policy=POLICY, n=[0]):  # noqa: B006
    n[0] += 1
    return ConnectorCall(
        execution_id=f"exec_{n[0]}", node_id="m", instance=f"m{n[0]}", connector="platform",
        action=action, input=data, idempotency_key=f"k{n[0]}",
        side_effects=action.endswith("write"), attempt=1,
        tenant_id=tenant or mem["tenant"], principal_id=principal, platform=policy,
    )  # fmt: skip


async def write(actions, mem, content, category="preference", **kw):
    done = await actions.run(call(mem, "memory.write", {"category": category,
                                                        "content": content}, **kw))  # fmt: skip
    return done.output["memory_id"]


async def recall(actions, mem, query, **kw):
    data = {"query": query} if query is not None else {}
    return (
        await actions.run(call(mem, "memory.read", {**data, **kw.pop("data", {})}, **kw))
    ).output


FACTS = [
    "prefers email over phone calls",
    "lives in Lisbon and works remotely",
    "allergic to peanuts so no food gifts",
    "invoice account number is 4411",
]


def kind(fact):
    return "account" if "invoice" in fact else "preference"


async def test_memories_come_back_closest_in_meaning_first(mem):
    embeddings = FakeEmbeddings(NOMIC_EMBED_TEXT)
    actions = PlatformActions(memory=mem["store"], embeddings=embeddings)
    for fact in FACTS:
        await write(actions, mem, fact, category=kind(fact))
    assert embeddings.embedded == 4  # each written with its vector
    out = await recall(actions, mem, "how should we contact them, email or phone")
    assert out["by_meaning"] is True
    assert out["memories"][0]["content"] == "prefers email over phone calls"
    assert all("similarity" in m for m in out["memories"])
    sims = [m["similarity"] for m in out["memories"]]
    assert sims == sorted(sims, reverse=True)
    # The same filters as before ranking: categories asked for, and permitted.
    only = await recall(actions, mem, "invoice account", data={"categories": ["account"]})
    assert [m["content"] for m in only["memories"]] == ["invoice account number is 4411"]
    # Without a query: newest first, as before, and no by_meaning.
    newest = await recall(actions, mem, None)
    assert newest["memories"][0]["content"] == FACTS[-1] and "by_meaning" not in newest


async def test_only_their_own_agents_active_memories_are_ranked(mem):
    actions = PlatformActions(memory=mem["store"], embeddings=FakeEmbeddings(NOMIC_EMBED_TEXT))
    await write(actions, mem, "prefers email over phone calls")
    await write(actions, mem, "bob prefers email too", principal="bob")
    await write(actions, mem, "globex alice prefers email", tenant=mem["globex"])
    other_agent = {**POLICY, "agent_id": "billing"}
    await write(actions, mem, "billing agent: prefers email invoices", policy=other_agent)
    pending = await actions.run(call(mem, "memory.write", {"category": "preference",
        "content": "maybe prefers email", "needs_confirmation": True}))  # fmt: skip
    assert pending.output["status"] == "pending_confirmation"
    out = await recall(actions, mem, "prefers email")
    assert [m["content"] for m in out["memories"]] == ["prefers email over phone calls"]


async def test_a_correction_is_embedded_again_before_its_next_recall(mem):
    embeddings = FakeEmbeddings(NOMIC_EMBED_TEXT)
    actions = PlatformActions(memory=mem["store"], embeddings=embeddings)
    mid = await write(actions, mem, "prefers email over phone calls")
    await write(actions, mem, "lives in Lisbon and works remotely")
    # The person corrects it (the gateway can't embed): the old vector no longer matches.
    await mem["store"].correct(mem["tenant"], principal_id="alice", memory_id=mid,
                               content="prefers phone calls in the morning")  # fmt: skip
    before = embeddings.embedded
    out = await recall(actions, mem, "phone calls in the morning")
    assert embeddings.embedded == before + 1  # only the corrected one
    assert out["memories"][0]["content"] == "prefers phone calls in the morning"
    await recall(actions, mem, "phone calls in the morning")
    assert embeddings.embedded == before + 1  # and only once


async def test_a_new_model_fills_in_at_recall_without_a_rebuild(mem):
    old = PlatformActions(memory=mem["store"], embeddings=FakeEmbeddings(NOMIC_EMBED_TEXT))
    for fact in FACTS:
        await write(old, mem, fact, category=kind(fact))
    other = ModelProfile("another-model", 1024)
    new_embeddings = FakeEmbeddings(other)
    new = PlatformActions(memory=mem["store"], embeddings=new_embeddings)
    out = await recall(new, mem, "allergic peanuts food")
    assert new_embeddings.embedded == 4 and out["by_meaning"] is True
    assert out["memories"][0]["content"] == "allergic to peanuts so no food gifts"
    async with mem["db"].tenant(mem["tenant"]) as conn:
        models = await conn.fetch(
            "SELECT model, count(*) AS n FROM memory_embeddings GROUP BY model ORDER BY model"
        )
    assert [(r["model"], r["n"]) for r in models] == [("another-model", 4),
                                                      (NOMIC_EMBED_TEXT.name, 4)]  # fmt: skip


async def test_without_an_embedding_server_the_newest_come_back_and_say_so(mem):
    down = FakeEmbeddings(NOMIC_EMBED_TEXT, unavailable=10)
    actions = PlatformActions(memory=mem["store"], embeddings=down)
    await write(actions, mem, "prefers email over phone calls")  # stored without a vector
    await write(actions, mem, "lives in Lisbon")
    out = await recall(actions, mem, "email")
    assert out["by_meaning"] is False
    newest_first = ["lives in Lisbon", "prefers email over phone calls"]
    assert [m["content"] for m in out["memories"]] == newest_first
    assert all("similarity" not in m for m in out["memories"])
    none = PlatformActions(memory=mem["store"])  # no embeddings configured at all
    assert (await recall(none, mem, "email"))["by_meaning"] is False
    # Once the server is back, the ones written while it was down are embedded at recall.
    up = PlatformActions(memory=mem["store"], embeddings=FakeEmbeddings(NOMIC_EMBED_TEXT))
    back = await recall(up, mem, "email phone")
    assert back["by_meaning"] is True
    assert back["memories"][0]["content"] == "prefers email over phone calls"


@pytest.mark.skipif(not EMBEDDINGS_URL, reason="set AGENT_BUILDER_EMBEDDINGS_URL (e.g. Ollama)")
async def test_a_real_model_recalls_by_meaning_not_words(mem):
    real = OpenAIEmbeddings(EMBEDDINGS_URL, NOMIC_EMBED_TEXT)
    actions = PlatformActions(memory=mem["store"], embeddings=real)
    for fact in FACTS:
        await write(actions, mem, fact, category=kind(fact))
    asked = {
        "what can't we send them as a present": "allergic to peanuts so no food gifts",
        "where are they based": "lives in Lisbon and works remotely",
        "best way to reach this customer": "prefers email over phone calls",
    }
    for question, expected in asked.items():
        out = await recall(actions, mem, question)
        assert out["by_meaning"] is True
        assert out["memories"][0]["content"] == expected, (question, out["memories"])


async def test_a_stale_vector_is_never_ranked(mem):
    """A correction landing after the embedding step, before ranking: the memory's old
    vector no longer matches its text, so it's left out rather than ranked on old words."""
    embeddings = FakeEmbeddings(NOMIC_EMBED_TEXT)
    actions = PlatformActions(memory=mem["store"], embeddings=embeddings)
    mid = await write(actions, mem, "prefers email over phone calls")
    await mem["store"].correct(mem["tenant"], principal_id="alice", memory_id=mid,
                               content="prefers letters by post")  # fmt: skip
    found = await mem["store"].recall(
        mem["tenant"], principal_id="alice", agent_id="helper", categories=["preference"],
        model=NOMIC_EMBED_TEXT.name, query_vector=await embeddings.embed_query("email"),
    )  # fmt: skip
    assert found == []
