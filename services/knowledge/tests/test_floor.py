from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from zerolag_knowledge.answer import REFUSAL, answer
from zerolag_knowledge.ingest import FakeEmbedder, ingest
from zerolag_knowledge.llm import FakeLLM
from zerolag_knowledge.models import KnowledgeBase
from zerolag_knowledge.retrieve import AnswerContext, Passage, calibrate_floor, recalibrate
from zerolag_knowledge.retrieve.floor import effective_floor, load_probes, percentile
from zerolag_knowledge.scope import Scope


class LengthReranker:
    """Scores the first candidate by the query's word count: a controllable stand-in."""

    async def rerank(self, query, candidates, top=12):
        return [replace(c, score=float(len(query.split()))) for c in candidates[:top]]


@pytest.fixture
async def session(kdb):
    maker = async_sessionmaker(kdb, expire_on_commit=False)
    async with maker() as s:
        s.add(KnowledgeBase(id="kb1", account_id="a1", name="KB", level="company"))
        await s.commit()
        yield s


async def doc(session, tmp_path, name, body):
    f = tmp_path / name
    f.write_text(body)
    return await ingest(session, "kb1", f, embedder=FakeEmbedder())


def test_there_are_forty_distinct_probes():
    probes = load_probes()
    assert len(probes) == 40 and len(set(probes)) == 40


def test_percentile_is_the_95th():
    xs = [float(i) for i in range(1, 101)]
    assert percentile(xs, 0.95) == pytest.approx(95.05)
    assert percentile([3.0], 0.95) == 3.0
    assert percentile([1.0, 2.0], 0.5) == 1.5


async def test_floor_is_the_95th_percentile_of_best_scores(session, tmp_path):
    d = await doc(session, tmp_path, "a.md", "# A\n\nweather sports cooking everything.\n")
    probes = ["w " * n for n in range(1, 21)]  # best scores 1..20
    floor = await calibrate_floor(
        session,
        Scope.of([d.id]),
        embedder=FakeEmbedder(),
        reranker=LengthReranker(),
        probes=probes,
    )
    assert floor == pytest.approx(percentile([float(n) for n in range(1, 21)], 0.95))


async def test_recalibrate_stores_the_floor_and_follows_new_documents(session, tmp_path):
    emb, rr = FakeEmbedder(), LengthReranker()
    d1 = await doc(session, tmp_path, "a.md", "# A\n\nweather sports cooking.\n")
    first = await recalibrate(
        session, "kb1", Scope.of([d1.id]), embedder=emb, reranker=rr, probes=["a b c"]
    )
    assert (await session.get(KnowledgeBase, "kb1")).relevance_floor == first == 3.0
    d2 = await doc(session, tmp_path, "b.md", "# B\n\nweather sports cooking again.\n")
    second = await recalibrate(
        session, "kb1", Scope.of([d1.id, d2.id]), embedder=emb, reranker=rr, probes=["a b c d e"]
    )
    await session.refresh(await session.get(KnowledgeBase, "kb1"))
    assert (await session.get(KnowledgeBase, "kb1")).relevance_floor == second == 5.0
    assert await recalibrate(session, "kb1", Scope.of([]), embedder=emb, reranker=rr) is None
    assert (await session.get(KnowledgeBase, "kb1")).relevance_floor is None


def test_effective_floor_prefers_the_knowledge_base():
    assert effective_floor(2.0, -3.0) == 2.0
    assert effective_floor(None, -3.0) == -3.0


async def test_answer_uses_the_knowledge_base_floor():
    ctx = AnswerContext([Passage(1, "d", "Doc", None, None, "x")], 5)
    llm = FakeLLM(reply="Yes [1].")
    a = await answer("q", ctx, llm=llm, model="m", floor=-3.0, kb_floor=4.0, best_score=1.0)
    assert a.text == REFUSAL and llm.calls == []
    a = await answer("q", ctx, llm=llm, model="m", floor=4.0, kb_floor=-1.0, best_score=1.0)
    assert a.text == "Yes [1]." and len(llm.calls) == 1
    a = await answer("q", ctx, llm=llm, model="m", floor=0.5, best_score=1.0)  # no kb floor
    assert len(llm.calls) == 2
