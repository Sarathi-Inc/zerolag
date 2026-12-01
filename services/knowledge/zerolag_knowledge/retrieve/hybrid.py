import asyncio
from dataclasses import dataclass, replace
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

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


async def hybrid(
    session: AsyncSession, scope: Scope, query: str, *, embedder: Embedder, k: int = 40
) -> list[Candidate]:
    if not scope.document_ids or not query.strip():
        return []
    ids = sorted(scope.document_ids)
    qvec = (
        "["
        + ",".join(f"{x:.7g}" for x in (await asyncio.to_thread(embedder.embed_query, query)))
        + "]"
    )
    # Keep scanning the HNSW index until k in-scope rows are found (pgvector >= 0.8).
    await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    vec = (await session.execute(_VECTOR_SQL, {"ids": ids, "qvec": qvec, "k": k})).all()
    kw = (await session.execute(_KEYWORD_SQL, {"ids": ids, "q": query, "k": k})).all()
    return rrf([[_candidate(r) for r in vec], [_candidate(r) for r in kw]])[:k]
