from sqlalchemy import text

from zerolag_knowledge.db import create_schema, make_sessionmaker
from zerolag_knowledge.models import Chunk, Document, KnowledgeBase
from zerolag_knowledge.scope import Scope


async def test_create_schema_is_idempotent(kdb):
    await create_schema(kdb)
    await create_schema(kdb)
    async with kdb.connect() as conn:
        names = (
            (
                await conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'knowledge'")
                )
            )
            .scalars()
            .all()
        )
    assert {"knowledge_bases", "documents", "chunks"} <= set(names)


async def test_vector_extension_available(kdb):
    async with kdb.connect() as conn:
        found = await conn.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
    assert found == 1


def test_scope_version_is_stable_and_order_independent():
    a = Scope.of(["b", "a", "c"])
    b = Scope.of(["c", "a", "b", "a"])
    assert a == b
    assert a.version == b.version and len(a.version) == 40
    assert Scope.of(["a"]).version != a.version
    assert a.document_ids == frozenset({"a", "b", "c"})


async def test_chunk_tsv_generated(kdb):
    sm = make_sessionmaker(kdb)
    async with sm() as s:
        s.add(KnowledgeBase(id="kb1", account_id="acc", name="KB", level="company"))
        await s.flush()
        s.add(
            Document(
                id="d1",
                kb_id="kb1",
                title="T",
                filename="t.txt",
                mime="text/plain",
                sha256="x",
                size=1,
            )
        )
        await s.flush()
        s.add(
            Chunk(
                id="c1",
                document_id="d1",
                kb_id="kb1",
                ordinal=0,
                text="The running dogs were jumping",
                header="Policies",
                unit_kind="section",
                embedding=[0.1] * 768,
            )
        )
        await s.commit()
    async with kdb.connect() as conn:
        tsv = await conn.scalar(text("SELECT tsv::text FROM knowledge.chunks WHERE id = 'c1'"))
        hit = await conn.scalar(
            text(
                "SELECT count(*) FROM knowledge.chunks "
                "WHERE tsv @@ plainto_tsquery('english', 'dog jump')"
            )
        )
    assert "'dog'" in tsv and "'jump'" in tsv and "'polici'" in tsv
    assert hit == 1


async def test_hnsw_and_gin_indexes_exist(kdb):
    async with kdb.connect() as conn:
        defs = (
            (
                await conn.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes WHERE schemaname='knowledge' AND tablename='chunks'"
                    )
                )
            )
            .scalars()
            .all()
        )
    joined = "\n".join(defs)
    assert "USING gin (tsv)" in joined
    assert "USING hnsw (embedding vector_cosine_ops)" in joined
    assert "(document_id)" in joined
