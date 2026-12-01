"""Graph-ranked retrieval: PPR, seeds, linking and graph passages, always inside the scope."""

import uuid

import pytest
from graph_helpers import corpus_ontology, ex, f, m
from sqlalchemy import select

from zerolag_knowledge.answer import render_passages, retrieve_context
from zerolag_knowledge.graph import store_extraction
from zerolag_knowledge.ingest.embed import FakeEmbedder
from zerolag_knowledge.models import Chunk, Document, Entity
from zerolag_knowledge.retrieve import PassThroughReranker
from zerolag_knowledge.retrieve.context import FactPassage, Source, build_graph_context
from zerolag_knowledge.retrieve.graph import graph_links, graph_rank
from zerolag_knowledge.retrieve.hybrid import Candidate
from zerolag_knowledge.retrieve.link import keyword_score, link, words
from zerolag_knowledge.retrieve.ppr import (
    build_adjacency,
    chunk_node,
    entity_node,
    ppr,
    seed_weights,
)
from zerolag_knowledge.retrieve.subgraph import clear_cache
from zerolag_knowledge.scope import Scope

# --- pure PPR ------------------------------------------------------------------------------------


def test_ppr_ranks_the_bridge_node_first():
    # amenity - project - (chunk mentions project and person) - person; a distractor far away
    adj = build_adjacency(
        [("amenity", "project", 1), ("person", "role", 1), ("other", "noise", 1)],
        [("project", "row"), ("person", "row"), ("other", "row2")],
    )
    scores = ppr(adj, {entity_node("amenity"): 1.0})
    not_seed = {k: v for k, v in scores.items() if k != entity_node("amenity")}
    assert max(not_seed, key=not_seed.get) == entity_node("project")
    chunks = {k: v for k, v in scores.items() if k.startswith("c:")}
    assert max(chunks, key=chunks.get) == chunk_node("row")
    assert scores[entity_node("person")] > scores.get(entity_node("other"), 0.0)
    assert scores.get(entity_node("other"), 0.0) == 0.0  # not connected: never reached
    assert abs(sum(scores.values()) - 1.0) < 1e-9


def test_ppr_ignores_seeds_outside_the_graph_and_scores_only_its_nodes():
    adj = build_adjacency([("a", "b", 1)], [])
    scores = ppr(adj, {entity_node("a"): 1.0, entity_node("outside"): 5.0})
    assert set(scores) == {entity_node("a"), entity_node("b")}
    assert ppr(adj, {entity_node("outside"): 1.0}) == {}
    assert ppr({}, {entity_node("a"): 1.0}) == {}


def test_ppr_alpha_zero_is_the_reset_vector():
    adj = build_adjacency([("a", "b", 1)], [])
    scores = ppr(adj, {entity_node("a"): 1.0}, alpha=0.0)
    assert scores[entity_node("a")] == pytest.approx(1.0)


def test_seed_weights_follow_hipporag():
    seeds = seed_weights(
        [("rare", 1.0), ("common", 1.0)],
        {"rare": 1, "common": 4},
        {"c1": 2.0, "c2": 1.0, "c3": 0.0},
    )
    # entity score / number of passages mentioning it
    assert seeds[entity_node("rare")] == pytest.approx(1.0)
    assert seeds[entity_node("common")] == pytest.approx(0.25)
    # passages: min-max normalised score * 0.05
    assert seeds[chunk_node("c1")] == pytest.approx(0.05)
    assert seeds[chunk_node("c2")] == pytest.approx(0.025)
    assert seeds[chunk_node("c3")] == pytest.approx(0.0)


def test_keyword_score():
    q = set(words("Who is the project head of Skyline Heights in Pune?"))
    assert keyword_score("Skyline Heights Pune", q) == 1.0
    assert keyword_score("Skyline Heights Mumbai", q) == pytest.approx(2 / 3)
    assert keyword_score("Palm Grove Goa", q) == 0.0
    assert keyword_score("2 BHK", set(words("price of a 2.5 BHK"))) == 0.0
    assert "2.5" in words("price of a 2.5 BHK")


def test_graph_context_keeps_chunk_text_and_the_budget():
    def cand(i, tokens):
        return Candidate(f"c{i}", "d", "Doc", None, f"text {i}", "page", str(i), i, tokens)

    fact = FactPassage("A —has amenity→ B", (Source("d", "Doc", "2"),))
    ctx = build_graph_context([cand(1, 2900), cand(2, 50)], [fact] * 3, 3000)
    assert next(p.kind for p in ctx.passages) == "chunk"
    assert ctx.token_count <= 3000 or len(ctx.passages) == 1
    ctx = build_graph_context([cand(1, 100), cand(2, 100)], [fact], 3000)
    assert [p.kind for p in ctx.passages] == ["chunk", "chunk", "fact"]
    assert ctx.passages[2].sources == fact.sources
    # facts never take more than a quarter of the budget
    many = [FactPassage("x" * 400, (Source("d", "Doc", "1"),))] * 10
    ctx = build_graph_context([cand(1, 100)], many, 3000)
    assert sum(1 for p in ctx.passages if p.kind == "fact") * 110 <= 750
    assert build_graph_context([], [fact], 3000).passages == []


# --- the scoped graph (database) -----------------------------------------------------------------


async def _doc(s, name, texts, kb="kb1", embedder=None):
    doc = Document(
        id=uuid.uuid4().hex,
        kb_id=kb,
        title=name,
        filename=f"{name}.md",
        mime="text/markdown",
        sha256=uuid.uuid4().hex,
        size=1,
        status="indexed",
    )
    s.add(doc)
    await s.flush()
    emb = embedder or FakeEmbedder()
    rows = [
        Chunk(
            id=uuid.uuid4().hex,
            document_id=doc.id,
            kb_id=kb,
            ordinal=i,
            text=t,
            header=name,
            unit_kind="section",
            unit_label=f"{name} §{i}",
            tokens=len(t) // 4 + 1,
            embedding=emb.embed_docs([t])[0],
        )
        for i, t in enumerate(texts)
    ]
    s.add_all(rows)
    await s.commit()
    return doc, rows


async def _put(s, chunk, extraction):
    await store_extraction(s, "a1", chunk, extraction, ontology=corpus_ontology())
    await s.commit()


async def _world(s):
    """A: Lakeview Pune has an orchid conservatory, and is developed by Corvane Urban Homes.
    B: Arjun Bhatt directs Corvane Urban Homes (B also restates the developer fact)."""
    clear_cache()
    a, (ca,) = await _doc(
        s, "brochure", ["Lakeview Pune has an orchid conservatory. Developer: Corvane Urban Homes."]
    )
    b, (cb,) = await _doc(
        s,
        "profile",
        ["Arjun Bhatt is the director of Corvane Urban Homes, which develops Lakeview."],
    )
    await _put(
        s,
        ca,
        ex(
            [
                m("Project", "Lakeview Pune", place="Pune"),
                m("Amenity", "Orchid conservatory"),
                m("Organisation", "Corvane Urban Homes"),
            ],
            [
                f("has_amenity", "Lakeview Pune", "Orchid conservatory"),
                f("developed_by", "Lakeview Pune", "Corvane Urban Homes"),
            ],
        ),
    )
    await _put(
        s,
        cb,
        ex(
            [
                m("Person", "Arjun Bhatt"),
                m("Organisation", "Corvane Urban Homes"),
                m("Project", "Lakeview Pune", place="Pune"),
            ],
            [
                f("directs", "Arjun Bhatt", "Corvane Urban Homes"),
                f("developed_by", "Lakeview Pune", "Corvane Urban Homes"),
            ],
        ),
    )
    from zerolag_knowledge.retrieve.facts import embed_fact_sources

    await embed_fact_sources(s, "a1", FakeEmbedder())
    await s.commit()
    ents = {e.name: e.id for e in await s.scalars(select(Entity))}
    return a, b, ca, cb, ents


async def test_ppr_never_visits_out_of_scope_facts(gsession):
    s = gsession
    a, b, ca, cb, ents = await _world(s)
    only_a = Scope.of([a.id])
    graph, links = await graph_links(
        s,
        "a1",
        only_a,
        "Who directs the developer of the project with an orchid conservatory?",
        embedder=FakeEmbedder(),
    )
    assert entity_node(ents["Arjun Bhatt"]) not in graph.adjacency  # B-only entity
    assert chunk_node(cb.id) not in graph.adjacency  # B's chunk
    assert {x.relation for x in graph.facts} == {"has_amenity", "developed_by"}
    g = await graph_rank(s, "a1", only_a, [], graph=graph, links=links)
    assert all(c.document_id == a.id for c in g.chunks)
    assert all(src.document_id == a.id for fp in g.facts for src in fp.sources)
    assert not any("Arjun" in fp.text for fp in g.facts)

    both = Scope.of([a.id, b.id])
    graph2, links2 = await graph_links(
        s,
        "a1",
        both,
        "Who directs the developer of the project with an orchid conservatory?",
        embedder=FakeEmbedder(),
    )
    g2 = await graph_rank(s, "a1", both, [], graph=graph2, links=links2)
    assert any(fp.text.startswith("Arjun Bhatt —directs→") for fp in g2.facts)
    assert {c.id for c in g2.chunks} >= {ca.id, cb.id}


async def test_graph_passages_cite_only_in_scope_sources(gsession):
    s = gsession
    _a, b, _ca, _cb, _ = await _world(s)
    only_b = Scope.of([b.id])
    ret = await retrieve_context(
        s,
        only_b,
        "Which company develops the project that Arjun Bhatt's company builds?",
        embedder=FakeEmbedder(),
        reranker=PassThroughReranker(),
        mode="graph",
        account_id="a1",
    )
    assert ret.route == "multihop"
    facts = [p for p in ret.context.passages if p.kind == "fact"]
    assert facts, "graph facts are shown"
    for p in ret.context.passages:
        assert p.document_id == b.id
        assert all(src.document_id == b.id for src in p.sources)
    # the developer fact is found in A and B; only B is cited, and A-only facts never show
    dev = next(p for p in facts if "developed by" in p.text)
    assert [src.unit_label for src in dev.sources] == ["profile §0"]
    assert not any("orchid" in p.text.lower() for p in ret.context.passages)
    rendered = render_passages(ret.context)
    assert "graph fact from profile, profile §0" in rendered
    assert "brochure" not in rendered


async def test_lookup_in_graph_mode_is_the_text_pipeline(gsession):
    s = gsession
    a, b, *_ = await _world(s)
    scope = Scope.of([a.id, b.id])
    kwargs = {"embedder": FakeEmbedder(), "reranker": PassThroughReranker()}
    q = "What amenity does Lakeview Pune have?"  # one linked entity, no structure
    text = await retrieve_context(s, scope, q, **kwargs)
    graph = await retrieve_context(s, scope, q, mode="graph", account_id="a1", **kwargs)
    assert graph.route == "lookup"
    assert graph.context == text.context


async def test_link_uses_in_scope_names_only(gsession):
    s = gsession
    a, _b, *_ = await _world(s)
    # the developer is named "Corvane Urban Homes" in both; Arjun appears only in B
    links = dict(
        await link(
            s, "a1", Scope.of([a.id]), "Arjun Bhatt of Corvane Urban Homes", embedder=FakeEmbedder()
        )
    )
    names = {e.id: e.name for e in await s.scalars(select(Entity))}
    assert "Arjun Bhatt" not in {names[e] for e in links}
    assert "Corvane Urban Homes" in {names[e] for e in links}


# --- eval harness pieces -------------------------------------------------------------------------


def test_cited_fact_counts_as_its_source_units():
    from zerolag_knowledge.evals.harness import passage_units
    from zerolag_knowledge.retrieve.context import Passage

    files = {"d1": "notice.pdf", "d2": "prices.xlsx"}
    chunk = Passage(1, "d1", "Notice", "1", 1, "text")
    fact = Passage(
        2,
        "d1",
        "Notice",
        "1",
        1,
        "A —has base price→ B",
        kind="fact",
        sources=(Source("d1", "Notice", "1"), Source("d2", "Prices", "S!r4")),
    )
    assert passage_units(chunk, files) == [("notice.pdf", "1")]
    assert passage_units(fact, files) == [("notice.pdf", "1"), ("prices.xlsx", "S!r4")]


async def test_spend_guard_refuses_past_the_cap():
    from zerolag_knowledge.evals.harness import SpendGuard
    from zerolag_knowledge.llm import FakeLLM, LLMError

    guard = SpendGuard(FakeLLM(reply="{}", cost_usd=0.03), cap_usd=0.05)
    await guard.complete("m1", "s", [], max_tokens=1)
    await guard.complete("m2", "s", [], max_tokens=1)
    with pytest.raises(LLMError):
        await guard.complete("m1", "s", [], max_tokens=1)
    assert guard.calls == {"m1": 1, "m2": 1}
    assert guard.refused == 1
    assert guard.spent == pytest.approx(0.06)


def test_synonymy_edges_join_same_name_nodes_unless_qualifiers_clash():
    from collections import Counter

    from zerolag_knowledge.retrieve.subgraph import synonyms

    names = {
        "o1": Counter({"Corvane Southern Estates Pvt Ltd": 1}),
        "o2": Counter({"Corvane Southern Estates": 2}),  # legal suffix dropped by normalise
        "p1": Counter({"Skyline Heights": 1}),
        "p2": Counter({"Skyline Heights": 1}),
        "v1": Counter({"86 lakh": 1}),
        "v2": Counter({"86 lakh": 1}),
        "x": Counter({"Corvane Southern Estates": 1}),
    }
    types = {"o1": "Organisation", "o2": "Organisation", "p1": "Project", "p2": "Project"}
    types |= {"v1": "Amount", "v2": "Amount", "x": "Person"}
    quals = {"p1": {"place": {"pune"}}, "p2": {"place": {"mumbai"}}}
    assert synonyms(names, types, frozenset({"v1", "v2"}), quals) == [("o1", "o2")]


def test_strict_scores_count_a_fact_as_its_first_source_only():
    from zerolag_knowledge.evals import metrics
    from zerolag_knowledge.evals.harness import passage_units, strict_scores
    from zerolag_knowledge.retrieve.context import Passage

    files = {"d1": "prices.xlsx", "d2": "notice.pdf"}
    chunk = Passage(1, "d1", "Prices", "S!r4", None, "row")
    # the fact's first source is the price list; the notice (the real source) comes second
    fact = Passage(
        2,
        "d1",
        "Prices",
        "S!r4",
        None,
        "A —has base price→ B",
        kind="fact",
        sources=(Source("d1", "Prices", "S!r4"), Source("d2", "Notice", "1")),
    )
    sources = [("notice.pdf", "1")]
    generous = [passage_units(p, files) for p in (chunk, fact)]
    strict = [passage_units(p, files, strict=True) for p in (chunk, fact)]
    assert strict[1] == [("prices.xlsx", "S!r4")]
    flat = [u for us in generous for u in us]
    assert metrics.hit_at_k(flat, sources, len(flat)) is True  # generous: "in context"
    got = strict_scores(strict, [2], sources, answered=True, qtype="superseded")
    assert got == {"hit_at_ctx_strict": 0.0, "citation_precision_strict": 0.0}
    cited = [u for u in generous[1]]
    assert metrics.citation_precision(cited, sources) == 0.5  # generous
    unans = strict_scores(strict, [], [], answered=False, qtype="unanswerable")
    assert unans == {"hit_at_ctx_strict": None, "citation_precision_strict": None}


def test_summary_has_strict_columns():
    from zerolag_knowledge.evals import metrics

    rows = [
        {
            "type": "lookup",
            "correct": 1.0,
            "citation_precision": 1.0,
            "citation_precision_strict": 0.5,
            "hit_at_ctx": 1.0,
            "hit_at_ctx_strict": 0.0,
            "retrieval_ms": 1.0,
        },
    ]
    s = metrics.summarise(rows)["all"]
    assert s["citation_precision_strict"] == 0.5 and s["citation_precision"] == 1.0
    assert s["hit_at_ctx_strict"] == 0.0 and s["hit_at_ctx"] == 1.0


async def test_fact_vectors_are_per_source_and_scope_filtered(gsession):
    from zerolag_knowledge.models import FactEmbedding
    from zerolag_knowledge.retrieve.facts import embed_fact_sources, retrieve_facts

    s = gsession
    a, b, ca, cb, _ = await _world(s)
    rows = {(r.chunk_id, r.text) for r in await s.scalars(select(FactEmbedding))}
    # the developer fact has a vector per source, worded as each chunk names the entities
    assert (ca.id, "Lakeview Pune developed by Corvane Urban Homes") in rows
    assert (cb.id, "Lakeview Pune developed by Corvane Urban Homes") in rows
    assert (cb.id, "Arjun Bhatt directs Corvane Urban Homes") in rows
    assert await embed_fact_sources(s, "a1", FakeEmbedder()) == 0  # nothing left to embed
    q = FakeEmbedder().embed_query("Arjun Bhatt directs Corvane")
    only_a = await retrieve_facts(s, "a1", Scope.of([a.id]), q)
    assert only_a and all(f.chunk_id == ca.id for f in only_a)
    assert not any("Arjun" in f.text for f in only_a)
    both = await retrieve_facts(s, "a1", Scope.of([a.id, b.id]), q)
    assert both[0].text == "Arjun Bhatt directs Corvane Urban Homes"
    assert both[0].score == 1.0 and min(f.score for f in both) == 0.0
    assert await retrieve_facts(s, "a2", Scope.of([a.id, b.id]), q) == []  # other account


async def test_hipporag_rank_stays_in_scope(gsession):
    from zerolag_knowledge.retrieve.graph import hipporag_rank

    s = gsession
    a, b, ca, cb, _ = await _world(s)
    only_a = Scope.of([a.id])
    graph, _ = await graph_links(
        s, "a1", only_a, "who directs the developer", embedder=FakeEmbedder()
    )
    h = await hipporag_rank(
        s, "a1", only_a, "Who directs Corvane Urban Homes?", embedder=FakeEmbedder(), graph=graph
    )
    assert h is not None
    assert all(c.document_id == a.id for c in h.chunks)
    assert all(src.document_id == a.id for fp in h.fact_passages for src in fp.sources)
    assert not any("Arjun" in fp.text for fp in h.fact_passages)
    both = Scope.of([a.id, b.id])
    graph2, _ = await graph_links(s, "a1", both, "x", embedder=FakeEmbedder())
    h2 = await hipporag_rank(
        s, "a1", both, "Who directs Corvane Urban Homes?", embedder=FakeEmbedder(), graph=graph2
    )
    assert any(fp.text.startswith("Arjun Bhatt —directs→") for fp in h2.fact_passages)
    assert h2.chunks[0].id in {ca.id, cb.id}
