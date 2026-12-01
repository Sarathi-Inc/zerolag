"""Dated content: a newer price notice beside the older price list.

Two jobs, both on the text candidates:
1. a price, rate or current-value question gets the dated chunks on the same subject from
   anywhere in scope (a keyword query over chunks that state an effective date), so a revision
   notice the question's own wording does not match is still in front of the model;
2. when two passages from different documents say much the same thing and both carry dates, the
   newer one goes first (the answer rule: newest wins, the earlier value is mentioned).
"""

import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.retrieve.hybrid import _COLS, Candidate, _candidate
from zerolag_knowledge.retrieve.rerank import Reranker
from zerolag_knowledge.scope import Scope

# Frozen settings (BASELINE.md, Plan 2 Task 3).
OVERLAP = 0.6  # shared share of the smaller passage's terms
MAX_ADDED = 2  # dated chunks added at most
DATED_K = 5  # candidates the dated keyword query returns before the rerank

_INTENT = re.compile(
    r"\b(price|prices|priced|pricing|rate|rates|cost|costs|fee|fees|charge|charges|brokerage|"
    r"commission|current|currently|latest|today|now|quote|how\s+much|per\s+sq)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?", re.IGNORECASE)
_STOP = frozenset(
    [
        "the",
        "a",
        "an",
        "of",
        "at",
        "in",
        "on",
        "for",
        "to",
        "is",
        "are",
        "was",
        "were",
        "be",
        "what",
        "which",
        "who",
        "how",
        "much",
        "many",
        "does",
        "do",
        "did",
        "and",
        "or",
        "with",
        "by",
        "from",
        "as",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "me",
        "my",
        "our",
        "your",
        "we",
        "you",
        "i",
        "can",
        "should",
        "would",
        "will",
        "if",
        "when",
        "where",
        "there",
        "their",
        "than",
        "then",
        "them",
    ]
)

_DATED_SQL = text(
    f"""
    SELECT {_COLS}
    FROM knowledge.chunks c JOIN knowledge.documents d ON d.id = c.document_id,
         to_tsquery('english', :q) AS query
    WHERE c.document_id = ANY(:ids) AND c.effective_date IS NOT NULL AND c.tsv @@ query
    ORDER BY ts_rank_cd(c.tsv, query) DESC, c.id
    LIMIT :k
    """
)


def has_value_intent(question: str) -> bool:
    return _INTENT.search(question) is not None


def terms(text_: str) -> set[str]:
    """Lower-case content words and numbers (two characters or more)."""
    return {w.lower() for w in _WORD.findall(text_) if len(w) > 1 and w.lower() not in _STOP}


def _or_query(question: str) -> str | None:
    ws = sorted(terms(question) - {w.lower() for w in _INTENT.findall(question)})
    ws = [w.replace(".", "") for w in ws]
    return " | ".join(ws) if ws else None


def overlap(a: Candidate, b: Candidate) -> float:
    """Shared terms (header and text) as a share of the smaller passage's terms."""
    ta, tb = terms((a.header or "") + " " + a.text), terms((b.header or "") + " " + b.text)
    small = min(len(ta), len(tb))
    return len(ta & tb) / small if small else 0.0


def order_newer_first(cands: list[Candidate]) -> list[Candidate]:
    """Where two dated passages from different documents overlap, the newer goes ahead of the
    older (moved up to just before it); nothing else moves."""
    out = list(cands)
    for i in range(len(out)):
        for j in range(i + 1, len(out)):
            a, b = out[i], out[j]
            if (
                a.document_id != b.document_id
                and a.effective_date
                and b.effective_date
                and b.effective_date > a.effective_date
                and overlap(a, b) >= OVERLAP
            ):
                out.insert(i, out.pop(j))
                break
    return out


async def dated_candidates(
    session: AsyncSession, scope: Scope, question: str, *, k: int = DATED_K
) -> list[Candidate]:
    q = _or_query(question)
    if not q or not scope.document_ids:
        return []
    rows = (
        await session.execute(_DATED_SQL, {"ids": sorted(scope.document_ids), "q": q, "k": k})
    ).all()
    return [_candidate(r) for r in rows]


async def apply_dates(
    session: AsyncSession,
    scope: Scope,
    question: str,
    ranked: list[Candidate],
    *,
    reranker: Reranker,
    floor: float | None,
    top: int = 12,
) -> list[Candidate]:
    """`ranked` with the dated chunks a value question needs, newer-first where passages repeat
    each other. Added chunks must clear the relevance floor themselves."""
    out = list(ranked)
    if ranked and has_value_intent(question):
        have = {c.id for c in out}
        extra = [c for c in await dated_candidates(session, scope, question) if c.id not in have]
        if extra:
            scored = await reranker.rerank(question, extra, top=MAX_ADDED)
            add = [c for c in scored if floor is None or c.score >= floor]
            # Merge by rerank score, so an added chunk takes only the place its score earns.
            out = sorted(out + add, key=lambda c: -c.score)
    return order_newer_first(out)
