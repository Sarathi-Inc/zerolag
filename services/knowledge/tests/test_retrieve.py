import statistics
import time
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from zerolag_knowledge.ingest import FakeEmbedder, FastEmbedder, ingest
from zerolag_knowledge.models import KnowledgeBase
from zerolag_knowledge.retrieve import (
    Candidate,
    FastReranker,
    PassThroughReranker,
    build_context,
    hybrid,
    rrf,
)
from zerolag_knowledge.scope import Scope

DOCS = Path(__file__).resolve().parent.parent / "evals" / "corpus1" / "documents"


@pytest.fixture
async def session(kdb):
    maker = async_sessionmaker(kdb, expire_on_commit=False)
    async with maker() as s:
        s.add(KnowledgeBase(id="kb1", account_id="a1", name="KB", level="company"))
        await s.commit()
        yield s


def cand(i: str, tokens: int = 10) -> Candidate:
    return Candidate(i, "d", "Doc", None, f"text {i}", "section", f"u{i}", None, tokens)


async def md(session, tmp_path, name: str, body: str, emb):
    f = tmp_path / name
    f.write_text(body)
    return await ingest(session, "kb1", f, embedder=emb)


async def test_keyword_and_meaning_find_in_scope_chunk(session, tmp_path):
    emb = FakeEmbedder()
    d = await md(
        session, tmp_path, "a.md", "# Cars\n\nThe zebracar warranty lasts nine years.\n", emb
    )
    scope = Scope.of([d.id])
    hits = await hybrid(session, scope, "zebracar", embedder=emb)
    assert hits and "zebracar" in hits[0].text and hits[0].doc_title == d.title
    # no shared keyword in tsquery stems, but the fake embedding still ranks by shared words
    hits = await hybrid(session, scope, "how long is warranty", embedder=emb)
    assert hits and "zebracar" in hits[0].text


async def test_out_of_scope_best_match_never_returned(session, tmp_path):
    emb = FakeEmbedder()
    inside = await md(session, tmp_path, "in.md", "# A\n\nGeneral office notes about lunch.\n", emb)
    outside = await md(
        session, tmp_path, "out.md", "# B\n\nThe quarterly zebracar budget is secret.\n", emb
    )
    hits = await hybrid(
        session, Scope.of([inside.id]), "quarterly zebracar budget secret", embedder=emb
    )
    assert all(h.document_id == inside.id for h in hits)
    both = await hybrid(
        session, Scope.of([inside.id, outside.id]), "quarterly zebracar budget secret", embedder=emb
    )
    assert both[0].document_id == outside.id


async def test_empty_scope_returns_nothing(session):
    assert await hybrid(session, Scope.of([]), "anything", embedder=FakeEmbedder()) == []


def test_rrf_ordering_on_constructed_case():
    a, b, c, d = (cand(x) for x in "abcd")
    out = rrf([[a, b, c], [b, d, a]])
    assert [x.id for x in out] == ["b", "a", "d", "c"]
    assert out[0].score == pytest.approx(1 / 62 + 1 / 61)
    assert out[2].score == pytest.approx(1 / 62)  # d: rank 2 in one list
    assert out[3].score == pytest.approx(1 / 63)


async def test_passthrough_reranker_keeps_order_and_score():
    cs = rrf([[cand("a"), cand("b"), cand("c")]])
    out = await PassThroughReranker().rerank("q", cs, top=2)
    assert [c.id for c in out] == ["a", "b"] and out[0].score == cs[0].score


def test_context_never_truncates_and_respects_budget():
    cs = [cand("a", 400), cand("b", 400), cand("c", 400)]
    ctx = build_context(cs, 900)
    assert [p.n for p in ctx.passages] == [1, 2] and ctx.token_count == 800
    assert [p.text for p in ctx.passages] == ["text a", "text b"]
    # the first chunk alone exceeds the budget: still included whole
    ctx = build_context(cs, 100)
    assert len(ctx.passages) == 1 and ctx.passages[0].text == "text a"
    assert (ctx.passages[0].document_id, ctx.passages[0].page) == ("d", None)
    assert build_context([], 100).passages == []
    # hard cap of 12 passages, and the 8000 max budget
    many = [cand(str(i), 1) for i in range(30)]
    assert len(build_context(many, 8000).passages) == 12
    big = [cand(str(i), 3000) for i in range(5)]
    assert len(build_context(big, 99999).passages) == 2


@pytest.mark.slow
async def test_real_models_price_question(session):
    emb, rr = FastEmbedder(), FastReranker()
    names = {
        "price": "price_list_2026.xlsx",
        "pune": "brochure_skyline_heights_pune.pdf",
        "policy": "cancellation_refund_policy.docx",
        "mumbai": "brochure_skyline_heights_mumbai.pdf",
    }
    docs = {k: await ingest(session, "kb1", DOCS / v, embedder=emb) for k, v in names.items()}
    scope = Scope.of(docs[k].id for k in ("price", "pune", "policy"))
    q = "What is the base price of a 3 BHK Large at Skyline Heights in Pune?"
    await rr.rerank(q, await hybrid(session, scope, q, embedder=emb))  # warm-up
    times = []
    for _ in range(5):
        t = time.perf_counter()
        top = await rr.rerank(q, await hybrid(session, scope, q, embedder=emb))
        times.append((time.perf_counter() - t) * 1000)
    print(f"\nretrieval+rerank p50 = {statistics.median(times):.0f} ms over {len(times)} runs")
    assert "Skyline Heights Pune!r8" in [c.unit_label for c in top[:3]]
    assert all(c.document_id != docs["mumbai"].id for c in top)
    mumbai_q = "Skyline Heights Mumbai possession date"
    out = await hybrid(session, scope, mumbai_q, embedder=emb)
    assert all(c.document_id != docs["mumbai"].id for c in out)


async def test_concurrent_and_sequential_queries_return_the_same_candidates(session, tmp_path):
    emb = FakeEmbedder()
    d1 = await md(
        session, tmp_path, "a.md", "# Cars\n\nThe zebracar warranty lasts nine years.\n", emb
    )
    d2 = await md(
        session,
        tmp_path,
        "b.md",
        "# Fees\n\nThe booking fee is refundable in zebracar sales.\n",
        emb,
    )
    scope = Scope.of([d1.id, d2.id])
    for q in ("zebracar warranty", "how long is the booking fee refundable"):
        both = await hybrid(session, scope, q, embedder=emb, concurrent=True)
        one = await hybrid(session, scope, q, embedder=emb, concurrent=False)
        assert both and [(c.id, c.score) for c in both] == [(c.id, c.score) for c in one]


def test_query_embedding_cache_skips_the_model_and_is_bounded():
    from zerolag_knowledge.ingest import embed as embed_mod

    class Counting(FastEmbedder):
        runs = 0

        def _run(self, texts):
            Counting.runs += 1
            return [[0.0] * 768 for _ in texts]

    e = Counting()
    a = e.embed_query("price of a flat")
    a[0] = 9.0  # callers cannot corrupt the cache
    assert e.embed_query("price of a flat")[0] == 0.0
    assert Counting.runs == 1
    for i in range(embed_mod.QUERY_CACHE_SIZE + 5):
        e.embed_query(f"q{i}")
    assert len(e._cache) == embed_mod.QUERY_CACHE_SIZE
    assert "price of a flat" not in e._cache  # the oldest entry went first


def test_models_load_once_across_threads(monkeypatch):
    import sys
    import threading
    import time
    import types

    from zerolag_knowledge.ingest import embed as embed_mod
    from zerolag_knowledge.retrieve import rerank as rerank_mod

    loads = []

    class Slow:
        def __init__(self, *a, **k):
            loads.append(1)
            time.sleep(0.05)

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=Slow))
    monkeypatch.setitem(
        sys.modules,
        "fastembed.rerank.cross_encoder",
        types.SimpleNamespace(TextCrossEncoder=Slow),
    )
    monkeypatch.setattr(embed_mod, "_MODELS", {})
    monkeypatch.setattr(rerank_mod, "_MODELS", {})
    for make, load in ((FastEmbedder, lambda o: o._load()), (FastReranker, lambda o: o._load())):
        loads.clear()
        objs = [make(cache_dir="/tmp/zl-test-cache") for _ in range(6)]
        threads = [threading.Thread(target=load, args=(o,)) for o in objs]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(loads) == 1


def test_default_rerank_depth_is_16():
    assert FastReranker().rerank_depth == 16
