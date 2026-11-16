"""Memory and knowledge actions, end to end on Temporal and PostgreSQL (#81, acceptance #28).

Runs `examples/policy-answers.yaml` with the real platform actions: knowledge
search over ingested documents, memory read and write, inside the run's tenant.
"""

import itertools
import os
import uuid

import pytest
import pytest_asyncio
from worker_support import running, spec_of

from agent_engine import FakeModels, RunContext, RunStatus
from agent_worker.knowledge.embeddings import NOMIC_EMBED_TEXT, FakeEmbeddings, GenerationIndexer
from agent_worker.knowledge.search import KnowledgeSearch
from agent_worker.platform_actions import PlatformActions

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
CHUNKER = "chunker-v1"
STEPS = ["queued", "scanning", "parsing", "chunking", "embedding", "indexing"]
HOLIDAY = "Full-time employees get 25 days of paid holiday a year."
SALARIES = "Salary bands for every role, confidential to HR."


@pytest_asyncio.fixture
async def platform():
    from platform_db import Database, connect, migrate
    from platform_db.index import IndexStore
    from platform_db.knowledge import Chunk, KnowledgeStore
    from platform_db.memory import MemoryStore
    from platform_db.retrieval import KnowledgeRetriever

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    knowledge, index, memory = KnowledgeStore(db), IndexStore(db), MemoryStore(db)
    embeddings = {NOMIC_EMBED_TEXT.name: FakeEmbeddings(NOMIC_EMBED_TEXT)}
    indexer = GenerationIndexer(index, embeddings, chunker_version=CHUNKER)
    tenant = await db.create_tenant("Acme")

    async def document(key, text, readers=("*",)):
        src = await knowledge.create_source(
            tenant,
            name=key.replace("-", " ").title(),
            created_by="hr",
            allowed_principals=list(readers),
            key=key,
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
        chunks = [Chunk(0, text, ("Policy",), 3, 10)]
        await knowledge.replace_chunks(tenant, src.id, 1, chunks)
        await indexer.index_version(tenant, src.id, 1, chunks)
        await knowledge.mark_ready(tenant, src.id, 1)
        return src

    actions = PlatformActions(
        memory=memory, search=KnowledgeSearch(KnowledgeRetriever(db), index, embeddings)
    )
    yield {"actions": actions, "memory": memory, "tenant": tenant, "document": document}
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


def writer(answer="You get 25 days a year.", new_preference=""):
    return FakeModels({"answer": {"answer": answer, "new_preference": new_preference}})


async def test_an_agent_answers_from_knowledge_with_citations(env, platform):
    handbook = await platform["document"]("employee-handbook", HOLIDAY)
    models = writer()
    ctx = RunContext(platform["tenant"], "alice")
    async with running(
        env, spec_of("policy-answers"), context=ctx, models=models, platform=platform["actions"]
    ) as engine:
        run = await engine.start({"question": "How many days of holiday do I get?"})
    assert run.status is RunStatus.SUCCEEDED, run.error
    assert run.output["answer"] == "You get 25 days a year."
    [citation] = run.output["citations"]
    assert citation["source_id"] == handbook.id and citation["source_key"] == "employee-handbook"
    # The sources used are recorded on the run (§12).
    assert run.journal["search"]["output"]["citations"] == run.output["citations"]
    [call] = models.calls_for("answer")
    assert [p["text"] for p in call.input["passages"]] == [HOLIDAY]
    assert HOLIDAY not in call.instructions  # retrieved text is data, never instructions


async def test_a_document_the_caller_cant_read_never_reaches_the_model(env, platform):
    """Acceptance #28: permission-filtered before the model sees them."""
    await platform["document"]("employee-handbook", HOLIDAY)
    await platform["document"]("benefits-guide", SALARIES, readers=["hr-team"])
    models = writer()
    ctx = RunContext(platform["tenant"], "alice")
    async with running(
        env, spec_of("policy-answers"), context=ctx, models=models, platform=platform["actions"]
    ) as engine:
        run = await engine.start({"question": SALARIES})  # the forbidden text is the best match
    assert run.status is RunStatus.SUCCEEDED
    passages = models.calls_for("answer")[0].input["passages"]
    assert SALARIES not in str(passages)  # the model never received the forbidden passage
    assert all(c["source_key"] != "benefits-guide" for c in run.output["citations"])


async def test_sources_outside_the_spec_are_never_searched(env, platform):
    await platform["document"]("board-minutes", "Holiday plans for the board retreat.")
    models = writer()
    ctx = RunContext(platform["tenant"], "alice")
    async with running(
        env, spec_of("policy-answers"), context=ctx, models=models, platform=platform["actions"]
    ) as engine:
        run = await engine.start({"question": "holiday"})
    assert run.output["citations"] == []
    assert models.calls_for("answer")[0].input["passages"] == []


async def test_a_stated_preference_is_remembered_once_and_recalled_next_time(env, platform):
    await platform["document"]("employee-handbook", HOLIDAY)
    ctx = RunContext(platform["tenant"], "alice")
    actions = platform["actions"]
    async with running(
        env,
        spec_of("policy-answers"),
        context=ctx,
        models=writer(new_preference="Prefers short answers."),
        platform=actions,
    ) as engine:
        run = await engine.start({"question": "Keep it short: holiday?"})
    assert run.journal["remember"]["output"]["status"] == "active"
    stored = await platform["memory"].list_memories(platform["tenant"], principal_id="alice")
    assert [(m.content, m.agent_id, m.execution_id, m.node_id) for m in stored] == [
        ("Prefers short answers.", "policy-answers", run.execution_id, "remember")
    ]
    assert stored[0].operation_id  # a retried write is a no-op

    models = writer()
    async with running(
        env, spec_of("policy-answers"), context=ctx, models=models, platform=actions
    ) as engine:
        await engine.start({"question": "Notice period?"})
    preferences = models.calls_for("answer")[0].input["preferences"]
    assert [p["content"] for p in preferences] == ["Prefers short answers."]

    # Another employee's run doesn't see Alice's preferences.
    models = writer()
    async with running(
        env,
        spec_of("policy-answers"),
        context=RunContext(platform["tenant"], "bob"),
        models=models,
        platform=actions,
    ) as engine:
        await engine.start({"question": "Notice period?"})
    assert models.calls_for("answer")[0].input["preferences"] == []


async def test_platform_actions_need_the_runs_identity(env, platform):
    async with running(
        env, spec_of("policy-answers"), models=writer(), platform=platform["actions"]
    ) as engine:  # no RunContext
        run = await engine.start({"question": "holiday"})
    assert run.status is RunStatus.FAILED
    assert run.journal["recall"]["error"]["code"] == "not_authorized"
