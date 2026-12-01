import asyncio
import json

import pytest
from graph_helpers import (
    corpus_ontology,
    count,
    entities,
    ex,
    f,
    m,
    make_doc,
)
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from zerolag_knowledge.graph import delete_document, store_extraction
from zerolag_knowledge.ingest import FakeEmbedder, ingest
from zerolag_knowledge.ingest.pipeline import KnowledgeError
from zerolag_knowledge.llm import FakeLLM
from zerolag_knowledge.models import (
    AttrValue,
    Chunk,
    Document,
    Entity,
    Fact,
    FactSource,
    KnowledgeBase,
    Mention,
    MergeLog,
)


async def put(session, chunk, extraction, account="a1"):
    await store_extraction(session, account, chunk, extraction, ontology=corpus_ontology())
    await session.commit()


def pune(extra_facts=(), attrs=None):
    return ex(
        [
            m("Project", "Skyline Heights Pune", attrs, place="Pune"),
            m("Organisation", "Corvane Urban Homes"),
        ],
        [f("developed_by", "Skyline Heights Pune", "Corvane Urban Homes"), *extra_facts],
    )


async def test_store_records_full_provenance(gsession):
    s = gsession
    doc, (c,) = await make_doc(s, name="brochure")
    await put(
        s,
        c,
        ex(
            [
                m("Project", "Skyline Heights Pune", {"rera_registration": "P52100048211"}),
                m("UnitType", "Skyline Heights Pune · 2 BHK", parent="Skyline Heights Pune"),
                m("Amount", "86 lakh"),
            ],
            [
                f("has_base_price", "Skyline Heights Pune · 2 BHK", "86 lakh", "2026-10-01"),
                f("has_unit_type", "Skyline Heights Pune", "Skyline Heights Pune · 2 BHK"),
            ],
        ),
    )
    mentions = list(await s.scalars(select(Mention)))
    assert len(mentions) == 3
    assert {(x.chunk_id, x.document_id) for x in mentions} == {(c.id, doc.id)}
    (value,) = await s.scalars(select(AttrValue))
    assert (value.name, value.value, value.chunk_id, value.document_id) == (
        "rera_registration",
        "P52100048211",
        c.id,
        doc.id,
    )
    facts = {x.relation: x for x in await s.scalars(select(Fact))}
    assert set(facts) == {"has_base_price", "has_unit_type", "part_of"}
    assert facts["has_base_price"].effective_date.isoformat() == "2026-10-01"
    sources = list(await s.scalars(select(FactSource)))
    assert len(sources) == 3 and {(x.chunk_id, x.document_id) for x in sources} == {(c.id, doc.id)}
    assert await count(s, MergeLog) == 3


async def test_a_fact_found_in_two_documents_has_two_sources(gsession):
    s = gsession
    a, (ca,) = await make_doc(s, name="a")
    b, (cb,) = await make_doc(s, "kb2", name="b")
    await put(s, ca, pune())
    await put(s, cb, pune())
    (fact,) = await s.scalars(select(Fact))
    sources = list(await s.scalars(select(FactSource).where(FactSource.fact_id == fact.id)))
    assert {x.document_id for x in sources} == {a.id, b.id}


async def test_delete_document_garbage_collects_orphans(gsession):
    s = gsession
    a, (ca,) = await make_doc(s, name="a")
    b, (cb,) = await make_doc(s, name="b")
    await put(s, ca, pune(attrs={"tower_count": "4"}))
    await put(
        s,
        cb,
        ex(
            [
                m("Project", "Skyline Heights Pune", {"tower_count": "5"}, place="Pune"),
                m("Organisation", "Corvane Urban Homes Pvt Ltd"),
                m("Amenity", "Rooftop jogging track"),
            ],
            [
                f("developed_by", "Skyline Heights Pune", "Corvane Urban Homes Pvt Ltd"),
                f("has_amenity", "Skyline Heights Pune", "Rooftop jogging track"),
            ],
        ),
    )
    (org,) = await entities(s, "Organisation")
    assert len(await entities(s, "Amenity")) == 1
    assert await count(s, Fact) == 2

    await delete_document(s, b.id)

    assert await s.get(Document, b.id) is None
    assert await s.scalar(select(Chunk).where(Chunk.document_id == b.id)) is None
    for model in (Mention, FactSource, AttrValue, MergeLog):
        assert await s.scalar(select(model).where(model.document_id == b.id)) is None
    assert await entities(s, "Amenity") == []  # only b mentioned it
    (fact,) = await s.scalars(select(Fact))  # has_amenity went; developed_by keeps a's source
    assert fact.relation == "developed_by"
    (src,) = await s.scalars(select(FactSource))
    assert src.document_id == a.id
    (left,) = await entities(s, "Organisation")
    assert left.id == org.id and left.name == "Corvane Urban Homes"
    assert left.aliases == []  # b's spelling is gone from the entity too
    values = [v.value for v in await s.scalars(select(AttrValue))]
    assert values == ["4"]

    await delete_document(s, a.id)
    assert await count(s, Entity) == 0 and await count(s, Fact) == 0


async def test_delete_keeps_other_accounts_untouched(gsession):
    s = gsession
    a, (ca,) = await make_doc(s, name="a")
    _, (cx,) = await make_doc(s, "kbx", name="x")
    await put(s, ca, pune())
    await put(s, cx, pune(), account="a2")
    await delete_document(s, a.id)
    assert {e.account_id for e in await s.scalars(select(Entity))} == {"a2"}
    assert await count(s, Fact) == 1


def _reply(price: str, date: str) -> str:
    return json.dumps(
        {
            "mentions": [
                {"type": "Project", "name": "Skyline Heights Pune", "span": "Skyline"},
                {
                    "type": "UnitType",
                    "name": "Skyline Heights Pune · 2 BHK",
                    "qualifier": {"parent": "Skyline Heights Pune"},
                    "attributes": {"base_price": price},
                    "span": "2 BHK",
                },
                {"type": "Amount", "name": price, "span": price},
            ],
            "facts": [
                {
                    "relation": "has_base_price",
                    "source": "Skyline Heights Pune · 2 BHK",
                    "target": price,
                    "effective_date": date,
                },
                {
                    "relation": "has_unit_type",
                    "source": "Skyline Heights Pune",
                    "target": "Skyline Heights Pune · 2 BHK",
                },
            ],
        }
    )


NOTICE = "# Price notice\n\nThe base price of the Skyline Heights Pune 2 BHK is {} from {}.\n"


async def test_changed_document_reingest_leaves_no_stale_facts(gsession, tmp_path):
    s = gsession
    path = tmp_path / "price_notice.md"
    ontology, emb = corpus_ontology(), FakeEmbedder()

    path.write_text(NOTICE.format("86 lakh", "1 July 2026"))
    v1 = await ingest(
        s,
        "kb1",
        path,
        embedder=emb,
        graph=True,
        ontology=ontology,
        llm=FakeLLM(reply=_reply("86 lakh", "2026-07-01")),
    )
    assert [e.name for e in await entities(s, "Amount")] == ["86 lakh"]
    assert v1.graph_failed_chunks == 0 and v1.graph_cost_usd > 0

    path.write_text(NOTICE.format("90 lakh", "1 October 2026"))
    v2 = await ingest(
        s,
        "kb1",
        path,
        embedder=emb,
        graph=True,
        ontology=ontology,
        llm=FakeLLM(reply=_reply("90 lakh", "2026-10-01")),
    )
    assert v2.id != v1.id and v2.version == 2
    await s.refresh(v1)
    assert v1.superseded_by == v2.id
    assert [e.name for e in await entities(s, "Amount")] == ["90 lakh"]
    for model in (Mention, FactSource, AttrValue, MergeLog):
        docs = set(await s.scalars(select(model.document_id)))
        assert docs == {v2.id}, model.__name__
    prices = [
        (fact.effective_date.isoformat() if fact.effective_date else None)
        for fact in await s.scalars(select(Fact).where(Fact.relation == "has_base_price"))
    ]
    assert prices == ["2026-10-01"]
    assert [v.value for v in await s.scalars(select(AttrValue))] == ["90 lakh"]
    assert len(await entities(s, "Project")) == 1 and len(await entities(s, "UnitType")) == 1


async def test_failed_extractions_are_counted_not_raised(gsession, tmp_path):
    s = gsession
    path = tmp_path / "notes.md"
    path.write_text(NOTICE.format("86 lakh", "1 July 2026"))
    doc = await ingest(
        s,
        "kb1",
        path,
        embedder=FakeEmbedder(),
        graph=True,
        ontology=corpus_ontology(),
        llm=FakeLLM(reply="this is not json"),
    )
    assert doc.status == "indexed" and doc.graph_failed_chunks >= 1
    assert await count(s, Entity) == 0


async def test_graph_is_off_by_default(gsession, tmp_path):
    s = gsession
    path = tmp_path / "notes.md"
    path.write_text(NOTICE.format("86 lakh", "1 July 2026"))
    llm = FakeLLM(reply=_reply("86 lakh", "2026-07-01"))
    doc = await ingest(s, "kb1", path, embedder=FakeEmbedder(), ontology=corpus_ontology(), llm=llm)
    assert doc.status == "indexed" and llm.calls == [] and await count(s, Entity) == 0


async def test_no_model_call_runs_inside_a_transaction(gsession, tmp_path):
    """Extraction happens before the locked write transaction, with no transaction open."""
    s = gsession
    path = tmp_path / "price_notice.md"
    path.write_text(NOTICE.format("86 lakh", "1 July 2026"))
    seen: list[bool] = []

    class WatchingLLM(FakeLLM):
        async def complete(self, *a, **kw):
            seen.append(s.in_transaction())
            return await super().complete(*a, **kw)

    old = await ingest(s, "kb1", path, embedder=FakeEmbedder())
    path.write_text(NOTICE.format("90 lakh", "1 October 2026"))
    doc = await ingest(
        s,
        "kb1",
        path,
        embedder=FakeEmbedder(),
        graph=True,
        ontology=corpus_ontology(),
        llm=WatchingLLM(reply=_reply("90 lakh", "2026-10-01")),
    )
    assert seen and not any(seen)
    assert doc.version == 2 and (await s.get(Document, old.id)).superseded_by == doc.id


class HookLLM(FakeLLM):
    """Runs `hook` (once) during the first model call, i.e. while the ingest is extracting."""

    def __init__(self, hook=None, delay: float = 0.0, **kw):
        super().__init__(**kw)
        self.hook, self.delay = hook, delay

    async def complete(self, *a, **kw):
        if self.hook is not None:
            hook, self.hook = self.hook, None
            await hook()
        if self.delay:
            await asyncio.sleep(self.delay)
        return await super().complete(*a, **kw)


def _notice(tmp_path, folder: str, price: str, when: str):
    d = tmp_path / folder
    d.mkdir(exist_ok=True)
    path = d / "price_notice.md"
    path.write_text(NOTICE.format(price, when))
    return path


async def _graph_ingest(session, path, llm, kb="kb1"):
    return await ingest(
        session, kb, path, embedder=FakeEmbedder(), graph=True, ontology=corpus_ontology(), llm=llm
    )


async def test_concurrent_uploads_of_one_filename_leave_one_current_version(
    kdb, gsession, tmp_path
):
    s = gsession
    await _graph_ingest(
        s, _notice(tmp_path, "v1", "86 lakh", "1 July 2026"), FakeLLM(reply=_reply("86 lakh", None))
    )
    maker = async_sessionmaker(kdb, expire_on_commit=False)

    async def upload(folder, price):
        async with maker() as other:
            return await _graph_ingest(
                other,
                _notice(tmp_path, folder, price, "1 October 2026"),
                HookLLM(delay=0.05, reply=_reply(price, "2026-10-01")),
            )

    await asyncio.gather(upload("a", "90 lakh"), upload("b", "95 lakh"))

    docs = list(await s.scalars(select(Document).execution_options(populate_existing=True)))
    current = [d for d in docs if d.superseded_by is None]
    assert len(docs) == 3 and len(current) == 1
    (cur,) = current
    assert sorted(d.version for d in docs) == [1, 2, 3] and cur.version == 3
    amounts = [e.name for e in await entities(s, "Amount")]
    assert len(amounts) == 1 and cur.sha256  # only the winner's price is left
    for model in (Mention, FactSource, AttrValue, Chunk):
        assert set(await s.scalars(select(model.document_id))) == {cur.id}, model.__name__


async def test_previous_version_deleted_during_extraction_is_no_crash(kdb, gsession, tmp_path):
    s = gsession
    v1 = await _graph_ingest(
        s, _notice(tmp_path, "v1", "86 lakh", "1 July 2026"), FakeLLM(reply=_reply("86 lakh", None))
    )
    maker = async_sessionmaker(kdb, expire_on_commit=False)

    async def delete_v1():
        async with maker() as other:
            await delete_document(other, v1.id)

    doc = await _graph_ingest(
        s,
        _notice(tmp_path, "v2", "90 lakh", "1 October 2026"),
        HookLLM(delete_v1, reply=_reply("90 lakh", "2026-10-01")),
    )
    assert (doc.status, doc.version, doc.superseded_by) == ("indexed", 1, None)
    assert [d.id for d in await s.scalars(select(Document))] == [doc.id]
    assert [e.name for e in await entities(s, "Amount")] == ["90 lakh"]


async def test_same_bytes_landing_during_extraction_win(kdb, gsession, tmp_path):
    s = gsession
    path = _notice(tmp_path, "v1", "86 lakh", "1 July 2026")
    maker = async_sessionmaker(kdb, expire_on_commit=False)
    landed: list[Document] = []

    async def upload_same():
        async with maker() as other:
            landed.append(await ingest(other, "kb1", path, embedder=FakeEmbedder()))

    doc = await _graph_ingest(s, path, HookLLM(upload_same, reply=_reply("86 lakh", None)))
    assert doc.id == landed[0].id
    assert await count(s, Document) == 1 and await count(s, Entity) == 0


async def test_knowledge_base_deleted_during_extraction_raises_a_sentence(kdb, gsession, tmp_path):
    s = gsession
    maker = async_sessionmaker(kdb, expire_on_commit=False)

    async def drop_kb():
        async with maker() as other:
            await other.execute(delete(KnowledgeBase).where(KnowledgeBase.id == "kb2"))
            await other.commit()

    with pytest.raises(KnowledgeError, match="no longer exists"):
        await _graph_ingest(
            s,
            _notice(tmp_path, "v1", "86 lakh", "1 July 2026"),
            HookLLM(drop_kb, reply=_reply("86 lakh", None)),
            kb="kb2",
        )
    assert await count(s, Document) == 0 and await count(s, Entity) == 0
