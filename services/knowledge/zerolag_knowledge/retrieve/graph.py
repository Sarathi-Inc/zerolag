"""Graph-ranked candidates for multihop questions: link, PPR, top facts and their chunks."""

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.retrieve.context import FactPassage, Source
from zerolag_knowledge.retrieve.hybrid import Candidate, _candidate
from zerolag_knowledge.retrieve.link import link
from zerolag_knowledge.retrieve.ppr import chunk_node, entity_node, ppr, seed_weights
from zerolag_knowledge.retrieve.subgraph import ScopeGraph, load_scope_graph
from zerolag_knowledge.scope import Scope

TOP_FACTS = 8
TOP_CHUNKS = 12
STRUCTURAL = frozenset({"part_of"})  # kept as edges, not shown as passages

_CHUNKS_SQL = text(
    """
    SELECT c.id, c.document_id, d.title AS doc_title, c.header, c.text, c.unit_kind,
           c.unit_label, c.page, c.tokens
    FROM knowledge.chunks c JOIN knowledge.documents d ON d.id = c.document_id
    WHERE c.id = ANY(:ids) AND c.document_id = ANY(:docs)
    """
)


@dataclass(frozen=True)
class GraphRanking:
    links: list[tuple[str, float]]
    linked_names: list[str]  # named (non-value, non-place) linked entities, for `route`
    chunks: list[Candidate]  # supporting chunks of the top facts, then PPR-ranked chunks
    facts: list[FactPassage]


def render_fact(graph: ScopeGraph, fact) -> str | None:
    s, t = graph.names.get(fact.source_id), graph.names.get(fact.target_id)
    if s is None or t is None:
        return None
    rel = fact.relation.replace("_", " ")
    when = f" (effective {fact.effective_date})" if fact.effective_date else ""
    return f"{s} —{rel}→ {t}{when}"


def linked_names(graph: ScopeGraph, links: list[tuple[str, float]], min_weight=1.0) -> list[str]:
    return [
        graph.names[e]
        for e, w in links
        if w >= min_weight
        and e not in graph.values
        and graph.types.get(e) != "Place"
        and e in graph.names
    ]


async def _chunks(session: AsyncSession, scope: Scope, ids: list[str]) -> dict[str, Candidate]:
    if not ids:
        return {}
    rows = await session.execute(_CHUNKS_SQL, {"ids": ids, "docs": sorted(scope.document_ids)})
    return {r.id: _candidate(r) for r in rows}


async def graph_links(
    session: AsyncSession, account_id: str, scope: Scope, question: str, *, embedder: Embedder
) -> tuple[ScopeGraph, list[tuple[str, float]]]:
    graph = await load_scope_graph(session, account_id, scope)
    links = await link(session, account_id, scope, question, embedder=embedder, graph=graph)
    return graph, links


async def graph_rank(
    session: AsyncSession,
    account_id: str,
    scope: Scope,
    candidates: list[Candidate],
    *,
    graph: ScopeGraph,
    links: list[tuple[str, float]],
    top_facts: int = TOP_FACTS,
    top_chunks: int = TOP_CHUNKS,
) -> GraphRanking:
    """Runs PPR from the linked entities and the hybrid candidates over the visible subgraph.

    Facts are scored by the PPR mass of their two ends. When a shown fact has siblings (same
    subject and relation, a different effective date), they are shown too, with their dates, so
    the answer model can apply the newest-wins rule.
    """
    names = linked_names(graph, links)
    seeds = seed_weights(
        links,
        {e: len(c) for e, c in graph.chunks_of.items()},
        {c.id: c.score for c in candidates},
    )
    scores = ppr(graph.adjacency, seeds)
    if not scores:
        return GraphRanking(links, names, [], [])

    def mass(f) -> float:
        return scores.get(entity_node(f.source_id), 0.0) + scores.get(entity_node(f.target_id), 0.0)

    shown = [f for f in graph.facts if f.relation not in STRUCTURAL and f.citations]
    ranked = sorted(shown, key=lambda f: (-mass(f), f.id))
    picked: list = []
    seen: set[str] = set()
    for f in ranked:
        if len(picked) >= top_facts:
            break
        if f.id in seen or mass(f) <= 0:
            continue
        group = [f] + [
            g
            for g in shown
            if g.id != f.id
            and g.source_id == f.source_id
            and g.relation == f.relation
            and g.effective_date != f.effective_date
        ]
        for g in group:
            if g.id not in seen:
                seen.add(g.id)
                picked.append(g)

    ppr_chunks = sorted(
        (n[2:] for n in scores if n.startswith("c:")),
        key=lambda c: (-scores[chunk_node(c)], c),
    )[:top_chunks]
    support = [c.chunk_id for f in picked for c in f.citations]
    want = list(dict.fromkeys(support + ppr_chunks))
    rows = await _chunks(session, scope, want)

    # Facts that read the same (split entities with one name) become one passage citing all
    # their in-scope sources.
    lines: dict[str, list[Source]] = {}
    for f in picked:
        line = render_fact(graph, f)
        sources = [
            Source(r.document_id, r.doc_title, r.unit_label, r.page)
            for c in f.citations
            if (r := rows.get(c.chunk_id)) is not None
        ]
        if line and sources:
            have = lines.setdefault(line, [])
            have.extend(s for s in sources if s not in have)
    facts = [FactPassage(line, tuple(srcs)) for line, srcs in lines.items()]
    return GraphRanking(links, names, [rows[c] for c in want if c in rows], facts)


# --- Round 2: HippoRAG 2's retrieval (query-to-fact, then PPR over passages) ---------------------

LINK_TOP_K = 5  # HippoRAG 2 `linking_top_k`
FACT_CANDIDATES = 20  # facts scored by the cross-encoder before keeping LINK_TOP_K
DENSE_K = 200  # HippoRAG 2 `retrieval_top_k`: passages seeded by dense similarity

_DENSE_SQL = text(
    """
    SELECT c.id, 1 - (c.embedding <=> CAST(:qvec AS vector)) AS cos
    FROM knowledge.chunks c
    WHERE c.document_id = ANY(:docs) AND c.embedding IS NOT NULL
    ORDER BY c.embedding <=> CAST(:qvec AS vector)
    LIMIT :k
    """
)


@dataclass(frozen=True)
class HippoRanking:
    facts: list  # ScoredFact, the kept top facts
    chunks: list[Candidate]  # passages ranked by PPR mass
    fact_passages: list[FactPassage]


def _vec(qvec: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in qvec) + "]"


async def hipporag_rank(
    session: AsyncSession,
    account_id: str,
    scope: Scope,
    question: str,
    *,
    embedder: Embedder,
    graph: ScopeGraph,
    reranker=None,
    link_top_k: int = LINK_TOP_K,
    fact_candidates: int = FACT_CANDIDATES,
    dense_k: int = DENSE_K,
    top_chunks: int = TOP_CHUNKS,
) -> HippoRanking | None:
    """HippoRAG 2 `retrieve`: score facts against the question, keep the top `link_top_k`
    (here re-ordered by the local cross-encoder instead of an LLM filter), seed PPR with their
    entities (fact score / passages mentioning the entity, averaged, top `link_top_k` entities)
    and every dense-retrieved passage (min-max score x 0.05), then rank passages by PPR mass.
    None when no in-scope fact exists: the caller falls back to text retrieval, as HippoRAG 2
    falls back to dense passage retrieval."""
    import asyncio

    from zerolag_knowledge.retrieve.facts import retrieve_facts

    qvec = await asyncio.to_thread(embedder.embed_query, question)
    visible = {f.id: f for f in graph.facts}
    cands = [
        f
        for f in await retrieve_facts(session, account_id, scope, qvec, k=fact_candidates)
        if f.fact_id in visible
    ]
    if not cands:
        return None
    if reranker is not None:
        as_cands = [
            Candidate(f.fact_id, "", "", None, f.text, "page", None, None, 0) for f in cands
        ]
        order = [c.id for c in await reranker.rerank(question, as_cands, top=link_top_k)]
        by_id = {f.fact_id: f for f in cands}
        top = [by_id[i] for i in order]
    else:
        top = cands[:link_top_k]

    # entity weights, as HippoRAG 2's graph_search_with_fact_entities
    total: dict[str, float] = {}
    count: dict[str, int] = {}
    for f in top:
        vf = visible[f.fact_id]
        for e in (vf.source_id, vf.target_id):
            n = len(graph.chunks_of.get(e, ()))
            total[e] = total.get(e, 0.0) + (f.score / n if n else f.score)
            count[e] = count.get(e, 0) + 1
    weights = {e: total[e] / count[e] for e in total}
    entity_seeds = sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))[:link_top_k]

    dense = (
        await session.execute(
            _DENSE_SQL, {"qvec": _vec(qvec), "docs": sorted(scope.document_ids), "k": dense_k}
        )
    ).all()
    passage_scores = {r.id: float(r.cos) for r in dense}
    seeds = seed_weights(entity_seeds, {}, passage_scores)
    adjacency = dict(graph.adjacency)
    for cid in passage_scores:  # every passage is a node in HippoRAG 2, even without entities
        adjacency.setdefault(chunk_node(cid), {})
    scores = ppr(adjacency, seeds)
    ranked = sorted(
        (n[2:] for n in scores if n.startswith("c:")), key=lambda c: (-scores[chunk_node(c)], c)
    )[:top_chunks]

    # fact passages: the kept facts (plus dated siblings), best-matching source cited first
    picked = []
    seen: set[str] = set()
    best_chunk = {f.fact_id: f.chunk_id for f in top}
    for f in top:
        vf = visible[f.fact_id]
        group = [vf] + [
            g
            for g in graph.facts
            if g.id != vf.id
            and g.source_id == vf.source_id
            and g.relation == vf.relation
            and g.effective_date != vf.effective_date
            and g.relation not in STRUCTURAL
        ]
        for g in group:
            if g.id not in seen:
                seen.add(g.id)
                picked.append(g)
    cite_ids = [c.chunk_id for g in picked for c in g.citations]
    rows = await _chunks(session, scope, list(dict.fromkeys(ranked + cite_ids)))
    lines: dict[str, list[Source]] = {}
    for g in picked:
        line = render_fact(graph, g)
        cites = sorted(g.citations, key=lambda c: c.chunk_id != best_chunk.get(g.id))
        srcs = [
            Source(r.document_id, r.doc_title, r.unit_label, r.page)
            for c in cites
            if (r := rows.get(c.chunk_id)) is not None
        ]
        if line and srcs:
            have = lines.setdefault(line, [])
            have.extend(s for s in srcs if s not in have)
    return HippoRanking(
        top,
        [rows[c] for c in ranked if c in rows],
        [FactPassage(line, tuple(s)) for line, s in lines.items()],
    )
