"""A relevance floor per knowledge base, calibrated from off-topic probe questions."""

from pathlib import Path

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.models import KnowledgeBase
from zerolag_knowledge.retrieve.hybrid import hybrid
from zerolag_knowledge.retrieve.rerank import Reranker
from zerolag_knowledge.scope import Scope

PERCENTILE = 0.95
PROBES_FILE = Path(__file__).with_name("probes.txt")


def load_probes() -> list[str]:
    return [ln.strip() for ln in PROBES_FILE.read_text().splitlines() if ln.strip()]


def percentile(values: list[float], q: float) -> float:
    """Linear-interpolation percentile (the numpy default)."""
    xs = sorted(values)
    pos = q * (len(xs) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


async def calibrate_floor(
    session: AsyncSession,
    scope: Scope,
    *,
    embedder: Embedder,
    reranker: Reranker,
    probes: list[str] | None = None,
) -> float:
    """The 95th percentile of the probes' best rerank scores in `scope`: the noise ceiling."""
    best: list[float] = []
    for q in probes if probes is not None else load_probes():
        cands = await hybrid(session, scope, q, embedder=embedder, k=40)
        ranked = await reranker.rerank(q, cands, top=12)
        if ranked:
            best.append(ranked[0].score)
    if not best:
        raise ValueError("No probe found any passage; the knowledge base is empty.")
    return percentile(best, PERCENTILE)


async def recalibrate(
    session: AsyncSession,
    kb_id: str,
    scope: Scope,
    *,
    embedder: Embedder,
    reranker: Reranker,
    probes: list[str] | None = None,
) -> float | None:
    """Recalibrates and stores the floor; call it after each ingest batch. An empty scope clears it."""
    floor = None
    if scope.document_ids:
        floor = await calibrate_floor(
            session, scope, embedder=embedder, reranker=reranker, probes=probes
        )
    await session.execute(
        update(KnowledgeBase).where(KnowledgeBase.id == kb_id).values(relevance_floor=floor)
    )
    await session.commit()
    return floor


def effective_floor(kb_floor: float | None, default: float | None) -> float | None:
    """The knowledge base's own floor when it has one, else the global default."""
    return kb_floor if kb_floor is not None else default
