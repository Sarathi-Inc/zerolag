from dataclasses import dataclass

from zerolag_knowledge.retrieve.hybrid import Candidate

MAX_PASSAGES = 12
MAX_BUDGET_TOKENS = 8000


@dataclass(frozen=True)
class Passage:
    n: int
    document_id: str
    doc_title: str
    unit_label: str | None
    page: int | None
    text: str


@dataclass(frozen=True)
class AnswerContext:
    passages: list[Passage]
    token_count: int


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
        passages.append(
            Passage(
                len(passages) + 1,
                cand.document_id,
                cand.doc_title,
                cand.unit_label,
                cand.page,
                cand.text,
            )
        )
        used += cand.tokens
    return AnswerContext(passages=passages, token_count=used)
