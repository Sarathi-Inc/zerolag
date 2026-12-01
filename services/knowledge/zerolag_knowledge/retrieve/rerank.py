import asyncio
import os
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.retrieve.hybrid import Candidate

DEFAULT_RERANK_MODEL = "BAAI/bge-reranker-base"  # MIT, via fastembed (Apache-2.0)


class Reranker(Protocol):
    async def rerank(
        self, query: str, candidates: list[Candidate], top: int = 12
    ) -> list[Candidate]: ...


class PassThroughReranker:
    """Keeps the fused order and the RRF score."""

    async def rerank(
        self, query: str, candidates: list[Candidate], top: int = 12
    ) -> list[Candidate]:
        return list(candidates[:top])


class FastReranker:
    """Cross-encoder reranker on CPU; `score` becomes the cross-encoder score."""

    def __init__(
        self, model: str | None = None, cache_dir: str | None = None, rerank_depth: int = 20
    ):
        self.rerank_depth = rerank_depth
        settings = KnowledgeSettings()
        self.model_name = model or settings.rerank_model or DEFAULT_RERANK_MODEL
        self.cache_dir = str(Path(cache_dir or settings.model_cache_dir).expanduser() / "fastembed")
        self._model = None

    def _load(self):
        if self._model is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            os.makedirs(self.cache_dir, exist_ok=True)
            self._model = TextCrossEncoder(self.model_name, cache_dir=self.cache_dir)
        return self._model

    def _score(self, query: str, docs: list[str]) -> list[float]:
        return [float(s) for s in self._load().rerank(query, docs)]

    async def rerank(
        self, query: str, candidates: list[Candidate], top: int = 12
    ) -> list[Candidate]:
        """Scores only the top `rerank_depth` fused candidates; the rest are dropped."""
        candidates = candidates[: self.rerank_depth]
        if not candidates:
            return []
        docs = [((c.header or "") + "\n" + c.text).strip() for c in candidates]
        scores = await asyncio.to_thread(self._score, query, docs)
        scored = [replace(c, score=float(s)) for c, s in zip(candidates, scores, strict=True)]
        scored.sort(key=lambda c: -c.score)
        return scored[:top]
