"""Fact embeddings and query-to-fact retrieval (HippoRAG 2's "recognition memory" step, without
its LLM filter).

HippoRAG 2 embeds every fact as the string of its (subject, predicate, object) triple and scores
the query against all of them (min-max normalised), keeps the top `linking_top_k` (5) after an
LLM filter, and seeds PPR from their entities. Here each fact SOURCE gets its own vector, worded
as that source chunk names the two entities, and the query is scored in SQL against the rows of
in-scope documents only, so a switched-off document never scores (or names) a fact. The LLM
filter is replaced by the local cross-encoder; there is no model call before answering.
"""

import asyncio
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.models import Fact, FactEmbedding, FactSource, Mention
from zerolag_knowledge.scope import Scope

EMBED_BATCH = 64


def fact_text(subject: str, relation: str, obj: str) -> str:
    return f"{subject} {relation.replace('_', ' ')} {obj}"


async def embed_fact_sources(
    session: AsyncSession, account_id: str, embedder: Embedder, *, document_id: str | None = None
) -> int:
    """Embed every fact source of the account (or of one document) that has no vector yet.
    Names come from the mentions in the source chunk itself. Flushes; returns rows added."""
    q = (
        select(FactSource.fact_id, FactSource.chunk_id, FactSource.document_id, Fact)
        .join(Fact, Fact.id == FactSource.fact_id)
        .outerjoin(
            FactEmbedding,
            (FactEmbedding.fact_id == FactSource.fact_id)
            & (FactEmbedding.chunk_id == FactSource.chunk_id),
        )
        .where(Fact.account_id == account_id, FactEmbedding.fact_id.is_(None))
    )
    if document_id is not None:
        q = q.where(FactSource.document_id == document_id)
    todo = (await session.execute(q)).all()
    if not todo:
        return 0
    chunks = {row.chunk_id for row in todo}
    names: dict[tuple[str, str], str] = {}  # (chunk, entity) -> surface name in that chunk
    for chunk_id, entity_id, name in await session.execute(
        select(Mention.chunk_id, Mention.entity_id, Mention.name).where(
            Mention.account_id == account_id, Mention.chunk_id.in_(chunks)
        )
    ):
        names.setdefault((chunk_id, entity_id), name)
    rows = []
    for fact_id, chunk_id, doc_id, fact in todo:
        s, o = names.get((chunk_id, fact.source_id)), names.get((chunk_id, fact.target_id))
        if s and o:
            rows.append((fact_id, chunk_id, doc_id, fact_text(s, fact.relation, o)))
    for i in range(0, len(rows), EMBED_BATCH):
        batch = rows[i : i + EMBED_BATCH]
        vecs = await asyncio.to_thread(embedder.embed_docs, [r[3] for r in batch])
        session.add_all(
            FactEmbedding(
                fact_id=f, chunk_id=c, account_id=account_id, document_id=d, text=t, embedding=v
            )
            for (f, c, d, t), v in zip(batch, vecs, strict=True)
        )
    await session.flush()
    return len(rows)


@dataclass(frozen=True)
class ScoredFact:
    fact_id: str
    chunk_id: str  # the best-matching in-scope source
    text: str
    cosine: float
    score: float  # min-max normalised over the scope's facts, as HippoRAG 2


_FACTS_SQL = text(
    """
    WITH scored AS (
        SELECT fact_id, chunk_id, text, 1 - (embedding <=> CAST(:qvec AS vector)) AS cos
        FROM knowledge.fact_embeddings
        WHERE account_id = :account AND document_id = ANY(:docs)
    ), best AS (
        SELECT DISTINCT ON (fact_id) fact_id, chunk_id, text, cos
        FROM scored ORDER BY fact_id, cos DESC
    )
    SELECT fact_id, chunk_id, text, cos,
           (SELECT min(cos) FROM best) AS lo, (SELECT max(cos) FROM best) AS hi
    FROM best ORDER BY cos DESC, fact_id LIMIT :k
    """
)


async def retrieve_facts(
    session: AsyncSession,
    account_id: str,
    scope: Scope,
    qvec: list[float],
    *,
    k: int = 20,
) -> list[ScoredFact]:
    """Top-k facts by cosine between the question and the fact's best in-scope source vector."""
    if not scope.document_ids:
        return []
    rows = await session.execute(
        _FACTS_SQL,
        {
            "qvec": "[" + ",".join(f"{x:.7g}" for x in qvec) + "]",
            "account": account_id,
            "docs": sorted(scope.document_ids),
            "k": k,
        },
    )
    out = []
    for r in rows:
        span = (r.hi - r.lo) if r.hi is not None and r.lo is not None else 0.0
        norm = (r.cos - r.lo) / span if span > 0 else 1.0
        out.append(ScoredFact(r.fact_id, r.chunk_id, r.text, float(r.cos), float(norm)))
    return out
