from dataclasses import dataclass
from datetime import date

from zerolag_knowledge.retrieve.hybrid import Candidate

MAX_PASSAGES = 12
MAX_FACTS = 10
MAX_BUDGET_TOKENS = 8000
FACT_SHARE = 0.25  # at most this share of the budget goes to graph facts


@dataclass(frozen=True)
class Source:
    """An in-scope chunk a graph fact was extracted from."""

    document_id: str
    doc_title: str
    unit_label: str | None
    page: int | None = None


@dataclass(frozen=True)
class Passage:
    n: int
    document_id: str
    doc_title: str
    unit_label: str | None
    page: int | None
    text: str
    kind: str = "chunk"  # chunk | fact
    sources: tuple[Source, ...] = ()  # a fact's in-scope sources; empty for a chunk
    effective_date: date | None = None  # shown as "(dated YYYY-MM-DD)"
    row_units: dict | None = None  # table row number -> page, for [n:r] citations


@dataclass(frozen=True)
class FactPassage:
    text: str  # "Subject —relation→ Object (effective YYYY-MM-DD)"
    sources: tuple[Source, ...]

    @property
    def tokens(self) -> int:
        # Approximate: 4 characters per token plus about 10 tokens per rendered source label.
        return max(1, (len(self.text) + 40 * len(self.sources)) // 4)


@dataclass(frozen=True)
class AnswerContext:
    passages: list[Passage]
    token_count: int


def _chunk_passage(n: int, cand: Candidate) -> Passage:
    return Passage(
        n,
        cand.document_id,
        cand.doc_title,
        cand.unit_label,
        cand.page,
        cand.text,
        effective_date=cand.effective_date,
        row_units=cand.row_units,
    )


def build_context(candidates: list[Candidate], budget_tokens: int) -> AnswerContext:
    """Whole chunks in rank order, numbered from 1, never truncated.

    Stops before a chunk that would exceed the budget. The first chunk is always included,
    so a non-empty candidate list never gives an empty context.
    """
    budget = min(budget_tokens, MAX_BUDGET_TOKENS)
    passages: list[Passage] = []
    used = 0
    for cand in candidates[:MAX_PASSAGES]:
        if passages and used + cand.tokens > budget:
            break
        passages.append(_chunk_passage(len(passages) + 1, cand))
        used += cand.tokens
    return AnswerContext(passages=passages, token_count=used)


def build_graph_context(
    candidates: list[Candidate], facts: list[FactPassage], budget_tokens: int
) -> AnswerContext:
    """Chunk text and graph facts in one budget (same default and cap as text mode).

    Chunk text is always included: the first chunk goes in first, whatever its size. Facts then
    take at most FACT_SHARE of the budget (and MAX_FACTS); the remaining chunks fill the rest in
    rank order, stopping before one that would exceed the budget. Chunks are numbered first, then
    facts. A fact passage carries only its in-scope sources.
    """
    budget = min(budget_tokens, MAX_BUDGET_TOKENS)
    if not candidates:
        return AnswerContext([], 0)
    chosen = [candidates[0]]
    used = candidates[0].tokens
    fact_budget = int(budget * FACT_SHARE)
    kept_facts: list[FactPassage] = []
    fact_used = 0
    for fp in facts:
        if len(kept_facts) >= MAX_FACTS or not fp.sources:
            continue
        if fact_used + fp.tokens > fact_budget or used + fact_used + fp.tokens > budget:
            break
        kept_facts.append(fp)
        fact_used += fp.tokens
    used += fact_used
    for cand in candidates[1:MAX_PASSAGES]:
        if used + cand.tokens > budget:
            break
        chosen.append(cand)
        used += cand.tokens
    passages = [_chunk_passage(i + 1, c) for i, c in enumerate(chosen)]
    for fp in kept_facts:
        first = fp.sources[0]
        passages.append(
            Passage(
                len(passages) + 1,
                first.document_id,
                first.doc_title,
                first.unit_label,
                first.page,
                fp.text,
                kind="fact",
                sources=fp.sources,
            )
        )
    return AnswerContext(passages=passages, token_count=used)
