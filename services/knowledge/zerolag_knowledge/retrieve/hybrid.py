import asyncio
from dataclasses import dataclass, replace
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.scope import Scope

RRF_K = 60

_COLS = """c.id, c.document_id, d.title AS doc_title, c.header, c.text, c.unit_kind,
           c.unit_label, c.page, c.tokens, c.row_units,
           COALESCE(c.effective_date, d.effective_date) AS eff_date,
           c.effective_date IS NOT NULL AS own_date"""

# The scope filter lives in the SQL of both queries: out-of-scope rows never leave the database.
_VECTOR_SQL = text(
    f"""
    SELECT {_COLS}
    FROM knowledge.chunks c JOIN knowledge.documents d ON d.id = c.document_id
    WHERE c.document_id = ANY(:ids) AND c.embedding IS NOT NULL
    ORDER BY c.embedding <=> CAST(:qvec AS vector)
    LIMIT :k
    """
)

_KEYWORD_SQL = text(
    f"""
    SELECT {_COLS}
    FROM knowledge.chunks c JOIN knowledge.documents d ON d.id = c.document_id,
         websearch_to_tsquery('english', :q) AS query
    WHERE c.document_id = ANY(:ids) AND c.tsv @@ query
    ORDER BY ts_rank_cd(c.tsv, query) DESC, c.id
    LIMIT :k
    """
)


@dataclass(frozen=True)
class Candidate:
    id: str
    document_id: str
    doc_title: str
    header: str | None
    text: str
    unit_kind: str
    unit_label: str | None
    page: int | None
    tokens: int
    score: float = 0.0
    row_units: dict | None = None
    # The chunk's own effective date, else its document's latest one.
    effective_date: date | None = None
    own_date: bool = False  # the date comes from this chunk's text


def _candidate(row) -> Candidate:
    return Candidate(
        id=row.id,
        document_id=row.document_id,
        doc_title=row.doc_title,
        header=row.header,
        text=row.text,
        unit_kind=row.unit_kind,
        unit_label=row.unit_label,
        page=row.page,
        tokens=row.tokens,
        row_units=row.row_units,
        effective_date=row.eff_date,
        own_date=row.own_date,
    )


def rrf(rankings: list[list[Candidate]], k: int = RRF_K) -> list[Candidate]:
    """Reciprocal rank fusion: score = sum 1/(k + rank), rank from 1. Ties keep first-seen order."""
    scores: dict[str, float] = {}
    first: dict[str, Candidate] = {}
    for ranking in rankings:
        for rank, cand in enumerate(ranking, start=1):
            scores[cand.id] = scores.get(cand.id, 0.0) + 1.0 / (k + rank)
            first.setdefault(cand.id, cand)
    order = sorted(scores, key=lambda i: -scores[i])  # stable: ties keep first-seen order
    return [replace(first[i], score=scores[i]) for i in order]


async def _vector_rows(
    session: AsyncSession, embedder: Embedder, ids: list[str], query: str, k: int
):
    qvec = (
        "["
        + ",".join(f"{x:.7g}" for x in (await asyncio.to_thread(embedder.embed_query, query)))
        + "]"
    )
    # Keep scanning the HNSW index until k in-scope rows are found (pgvector >= 0.8).
    await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    return (await session.execute(_VECTOR_SQL, {"ids": ids, "qvec": qvec, "k": k})).all()


async def _keyword_rows(session: AsyncSession, ids: list[str], query: str, k: int):
    return (await session.execute(_KEYWORD_SQL, {"ids": ids, "q": query, "k": k})).all()


async def hybrid(
    session: AsyncSession,
    scope: Scope,
    query: str,
    *,
    embedder: Embedder,
    k: int = 40,
    concurrent: bool = True,
) -> list[Candidate]:
    """Vector and keyword search fused with RRF. With an engine behind the session, the keyword
    query runs on its own connection while the query is embedded and searched by vector; the
    candidates are the same as when run one after the other (the session sees only committed
    rows on the second connection, which is all a read request has)."""
    if not scope.document_ids or not query.strip():
        return []
    ids = sorted(scope.document_ids)
    engine = session.bind if concurrent else None
    if isinstance(engine, AsyncEngine):

        async def keyword():
            async with AsyncSession(engine, expire_on_commit=False) as other:
                return await _keyword_rows(other, ids, query, k)

        vec, kw = await asyncio.gather(_vector_rows(session, embedder, ids, query, k), keyword())
    else:
        vec = await _vector_rows(session, embedder, ids, query, k)
        kw = await _keyword_rows(session, ids, query, k)
    return rrf([[_candidate(r) for r in vec], [_candidate(r) for r in kw]])[:k]
