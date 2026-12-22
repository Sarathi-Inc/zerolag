"""Passage retrieval for one agent scope: hybrid search, rerank, per-base floors, citations.

Shared by the Studio's "try it" search and the agent-facing `/knowledge/search`."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.knowledge import jobs
from zerolag_knowledge.answer import retrieve_context
from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.models import Document, KnowledgeBase
from zerolag_knowledge.retrieve import build_context, hybrid, needs_second_pass
from zerolag_knowledge.retrieve.dated import apply_dates
from zerolag_knowledge.retrieve.floor import effective_floor
from zerolag_knowledge.retrieve.two_pass import second_pass
from zerolag_knowledge.scope import Scope


async def retrieve_passages(
    db: AsyncSession,
    app,
    agent_scope: Scope,
    query: str,
    *,
    k: int | None = None,
) -> tuple[list[dict], bool]:
    """Cited passages {n, text, document, unit, page} for a query, and whether nothing
    relevant was found. An empty scope refuses without touching the models.

    Graph mode reads one account's graph, so it runs only when every in-scope document's
    base belongs to the same account; a scope spanning accounts (a person's own collections
    plus a colleague's group one) uses text retrieval."""
    if not agent_scope.document_ids:
        return [], True
    embedder, reranker = await jobs.models(app)
    cfg = KnowledgeSettings()
    # Each document's own base decides its floor (the base's calibrated one, else the default).
    rows = (
        await db.execute(
            select(Document.id, KnowledgeBase.relevance_floor, KnowledgeBase.account_id)
            .join(KnowledgeBase, KnowledgeBase.id == Document.kb_id)
            .where(Document.id.in_(agent_scope.document_ids))
        )
    ).all()
    floors = {doc_id: effective_floor(f, cfg.relevance_floor) for doc_id, f, _ in rows}
    accounts = {account for _, _, account in rows}
    known = [f for f in floors.values() if f is not None]
    lowest = min(known) if known and len(known) == len(floors) else None

    if cfg.retrieval_mode == "graph" and len(accounts) == 1:
        (account_id,) = accounts
        result = await retrieve_context(
            db, agent_scope, query, embedder=embedder, reranker=reranker,
            budget_tokens=cfg.context_tokens, mode="graph", account_id=account_id,
            floor=lowest, two_pass=False,
        )  # fmt: skip
        keep = result.context.passages
        if lowest is not None and result.best_score is not None and result.best_score < lowest:
            keep = []
    else:
        cands = await hybrid(db, agent_scope, query, embedder=embedder, k=40)
        ranked = await reranker.rerank(query, cands, top=12)
        best = ranked[0].score if ranked else None
        if cfg.two_pass and ranked and needs_second_pass(query, best, lowest):
            ranked = await second_pass(
                db, agent_scope, query, cands, ranked,
                embedder=embedder, reranker=reranker, k=40, top=12,
            )  # fmt: skip
        # A passage below its own base's floor is not relevant there, whatever the others score.
        ranked = [
            c
            for c in ranked
            if floors.get(c.document_id) is None or c.score >= floors[c.document_id]
        ]
        # Same order as the eval harness (answer.retrieve_context): dated content after the floor.
        if cfg.dated and ranked:
            ranked = await apply_dates(
                db, agent_scope, query, ranked, reranker=reranker, floor=lowest, top=12
            )
        keep = build_context(ranked, cfg.context_tokens).passages
    if k is not None:
        keep = keep[:k]
    refused = not keep
    passages = []
    for p in keep:
        title = p.doc_title or (p.sources[0].doc_title if p.sources else "")
        unit = p.unit_label or (p.sources[0].unit_label if p.sources else None)
        page = p.page if p.page is not None else (p.sources[0].page if p.sources else None)
        eff = p.effective_date.isoformat() if p.effective_date else None
        passages.append(
            {
                "n": p.n,
                "text": p.text,
                "document": title,
                "unit": unit,
                "page": page,
                "effective_date": eff,
            }
        )
    return passages, refused
