"""Second-pass retrieval for multi-step questions. No model call.

The first pass answers the question as asked. The passages it finds often name the thing the
question only points at ("the project led by Meera Rao" -> "Lakeview Towers", "86 lakh"). The
second pass searches again with the question plus those salient terms, fuses both candidate
lists with RRF and reranks once. The scope filter is in the SQL of both passes.
"""

import re

from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.retrieve.hybrid import RRF_K, Candidate, hybrid, rrf
from zerolag_knowledge.retrieve.rerank import Reranker
from zerolag_knowledge.retrieve.route import route_reason
from zerolag_knowledge.scope import Scope

TOP_PASSAGES = 3  # passages the terms are taken from
MAX_TERMS = 6
FLOOR_MARGIN = 2.0  # a top score below floor + margin is a weak first pass

_NAME = re.compile(r"\b[A-Z][\w&'’-]*(?:\s+[A-Z][\w&'’-]*){1,4}\b")
_UNITS = (
    r"lakhs?|crores?|cr|million|billion|thousand|mn|bn|sq\.?\s?ft|sq\.?\s?m|sqft|"
    r"percent|%|kg|km|years?|months?|days?|units?"
)
_NUMBER = re.compile(
    rf"[₹$€£]\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:{_UNITS})\b)?"  # currency sign, unit optional
    rf"|\b\d[\d,]*(?:\.\d+)?\s?(?:{_UNITS})(?![\w])",
    re.IGNORECASE,
)


def salient_terms(
    question: str, passages: list[Candidate], *, top: int = TOP_PASSAGES, cap: int = MAX_TERMS
) -> list[str]:
    """Capitalised multi-word names and numbers with units from the top passages that are not
    already in the question (case-insensitive), in order of first appearance, at most `cap`."""
    q = " ".join(question.lower().split())
    seen: set[str] = set()
    terms: list[str] = []
    for p in passages[:top]:
        text = (p.header + "\n" if p.header else "") + p.text
        found = [
            (m.start(), m.group().strip()) for rx in (_NAME, _NUMBER) for m in rx.finditer(text)
        ]
        for _, term in sorted(found):
            term = " ".join(term.split())
            key = term.lower()
            if key in q or key in seen:
                continue
            seen.add(key)
            terms.append(term)
            if len(terms) >= cap:
                return terms
    return terms


def explicit_multistep(question: str) -> bool:
    """Explicit multi-step cues only: comparison or aggregation words, "which ... that/who", or two
    or more separate capitalised names. A question with no entity wording is not a cue."""
    if route_reason(question, ["x"]):  # one dummy entity: the entity-count rules stay silent
        return True
    return len(_NAME.findall(question)) >= 2


def needs_second_pass(question: str, first_top_score: float | None, floor: float | None) -> bool:
    """An explicit multi-step cue, or a FIRST-pass top score under floor + 2 (the floor is
    calibrated on first-pass scores, so the fused score is never compared with it)."""
    if explicit_multistep(question):
        return True
    return (
        first_top_score is not None and floor is not None and first_top_score < floor + FLOOR_MARGIN
    )


async def second_pass(
    session: AsyncSession,
    scope: Scope,
    question: str,
    first_cands: list[Candidate],
    first_ranked: list[Candidate],
    *,
    embedder: Embedder,
    reranker: Reranker,
    k: int = 40,
    top: int = 12,
) -> list[Candidate]:
    """Searches again with the salient terms of `first_ranked` and reranks the fused lists.
    With no new term, returns `first_ranked` unchanged."""
    terms = salient_terms(question, first_ranked)
    if not terms:
        return first_ranked
    second = await hybrid(session, scope, question + " " + " ".join(terms), embedder=embedder, k=k)
    fused = rrf([first_cands, second], RRF_K)
    return await reranker.rerank(question, fused, top=top)


async def two_pass(
    session: AsyncSession,
    scope: Scope,
    question: str,
    *,
    embedder: Embedder,
    reranker: Reranker,
    k: int = 40,
    top: int = 12,
) -> list[Candidate]:
    """First pass as usual, then the second pass; the reranked fused candidates."""
    cands = await hybrid(session, scope, question, embedder=embedder, k=k)
    ranked = await reranker.rerank(question, cands, top=top)
    return await second_pass(
        session, scope, question, cands, ranked, embedder=embedder, reranker=reranker, k=k, top=top
    )
