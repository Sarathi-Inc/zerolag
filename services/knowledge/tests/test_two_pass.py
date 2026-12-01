import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from zerolag_knowledge.answer import retrieve_context
from zerolag_knowledge.ingest import FakeEmbedder, ingest
from zerolag_knowledge.models import KnowledgeBase
from zerolag_knowledge.retrieve import (
    Candidate,
    PassThroughReranker,
    hybrid,
    needs_second_pass,
    salient_terms,
    two_pass,
)
from zerolag_knowledge.retrieve.two_pass import explicit_multistep
from zerolag_knowledge.scope import Scope


def cand(text: str, header: str | None = None) -> Candidate:
    return Candidate("c", "d", "Doc", header, text, "section", None, None, 10)


def test_terms_names_and_numbers_not_in_question():
    c = cand("The project is led by Meera Rao with Lakeview Towers priced at 86 lakh.")
    terms = salient_terms("Who leads the project?", [c])
    assert "Meera Rao" in terms and "Lakeview Towers" in terms and "86 lakh" in terms


def test_terms_skip_question_words_case_insensitively():
    c = cand("Lakeview Towers has 1,450 sq ft flats.")
    terms = salient_terms("what is in lakeview towers?", [c])
    assert terms == ["1,450 sq ft"]


@pytest.mark.parametrize("num", ["₹1.2 Cr", "$430.0 million", "86 lakh", "1,450 sq ft"])
def test_terms_numbers_with_units(num):
    assert salient_terms("Tell me more", [cand(f"The price is {num} in total.")]) == [num]


def test_terms_cap_top_three_and_single_words_ignored():
    names = [f"Alpha{c} Beta{c}" for c in "ABCDEFGH"]
    passages = [cand(" and ".join(names[:4])), cand(names[4]), cand(names[5]), cand(names[6])]
    terms = salient_terms("q", passages)
    assert len(terms) == 6 and "AlphaG BetaG" not in terms
    assert salient_terms("q", [cand("Only Rain and snow, Tuesday.")]) == ["Only Rain"]
    assert salient_terms("q", [cand("just Tuesday and lowercase words")]) == []


def test_trigger_rules():
    lookup_q = "What is the carpet area of the 2 BHK at Skyline Heights Pune?"
    assert not explicit_multistep(lookup_q)
    assert not needs_second_pass(lookup_q, 5.0, -3.0)
    assert not needs_second_pass("what is the warranty period?", 5.0, -3.0)  # no entity: no cue
    assert not needs_second_pass(lookup_q, -1.0, -3.0)  # == floor + 2
    assert not needs_second_pass(lookup_q, None, -3.0)
    assert needs_second_pass(lookup_q, -1.5, -3.0)  # weak first pass
    for q in (
        "Which project that Meera Rao leads is cheapest?",
        "Compare the price of Skyline Heights and Lakeview Towers",
        "What is the total payroll?",
        "Who approved the budget for Skyline Heights and for Lakeview Towers?",
    ):
        assert needs_second_pass(q, 99.0, -3.0), q


async def test_refusal_floor_sees_first_pass_score(session, tmp_path):
    emb = FakeEmbedder()
    d = await md(session, tmp_path, "t.md", FIRST, emb)
    scope = Scope.of([d.id])
    kw = {"embedder": emb, "reranker": PassThroughReranker(), "two_pass": True}
    ret = await retrieve_context(session, scope, "compare zebracar lead", floor=-3.0, **kw)
    base = await retrieve_context(session, scope, "compare zebracar lead", two_pass=False,
                                  embedder=emb, reranker=PassThroughReranker(), floor=-3.0)  # fmt: skip
    assert ret.two_pass and ret.best_score == base.best_score


@pytest.fixture
async def session(kdb):
    maker = async_sessionmaker(kdb, expire_on_commit=False)
    async with maker() as s:
        s.add(KnowledgeBase(id="kb1", account_id="a1", name="KB", level="company"))
        await s.commit()
        yield s


async def md(session, tmp_path, name, body, emb):
    f = tmp_path / name
    f.write_text(body)
    return await ingest(session, "kb1", f, embedder=emb)


FIRST = "# Team\n\nThe zebracar lead manager is Meera Rao Singh.\n"
SECOND = "# People\n\nMeera Rao Singh approved a payroll of 86 lakh.\n"
FILLER = "# Misc\n\nZebracar lead budget forecast notes for the quarter.\n"


async def corpus(session, tmp_path, emb):
    a = await md(session, tmp_path, "team.md", FIRST, emb)
    b = await md(session, tmp_path, "people.md", SECOND, emb)
    d = await md(session, tmp_path, "misc.md", FILLER, emb)
    return a, b, d


async def test_second_hop_found_only_by_two_pass(session, tmp_path):
    emb = FakeEmbedder()
    a, b, d = await corpus(session, tmp_path, emb)
    scope = Scope.of([a.id, b.id, d.id])
    first = await hybrid(session, scope, "zebracar lead", embedder=emb, k=2)
    assert b.id not in {h.document_id for h in first}
    out = await two_pass(
        session, scope, "zebracar lead", embedder=emb, reranker=PassThroughReranker(), k=2
    )
    assert b.id in {c.document_id for c in out}


async def test_two_pass_never_returns_out_of_scope(session, tmp_path):
    emb = FakeEmbedder()
    a = await md(session, tmp_path, "team.md", FIRST, emb)
    await md(session, tmp_path, "people.md", SECOND, emb)
    out = await two_pass(
        session, Scope.of([a.id]), "zebracar lead", embedder=emb, reranker=PassThroughReranker()
    )
    assert out and all(c.document_id == a.id for c in out)
    assert (
        await two_pass(
            session, Scope.of([]), "zebracar lead", embedder=emb, reranker=PassThroughReranker()
        )
        == []
    )


async def test_retrieve_context_runs_second_pass_only_when_enabled(session, tmp_path):
    emb = FakeEmbedder()
    a, b, d = await corpus(session, tmp_path, emb)
    scope = Scope.of([a.id, b.id, d.id])
    kw = {"embedder": emb, "reranker": PassThroughReranker(), "k": 2, "floor": -3.0}
    on = await retrieve_context(session, scope, "compare zebracar lead", two_pass=True, **kw)
    off = await retrieve_context(session, scope, "compare zebracar lead", two_pass=False, **kw)
    assert on.two_pass and not off.two_pass
    assert b.id in {p.document_id for p in on.context.passages}
    assert b.id not in {p.document_id for p in off.context.passages}
