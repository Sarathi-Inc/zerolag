"""Knowledge search for agents: the query side of retrieval (#80).

Embeds the query with the model of the tenant's active index generation, then
runs the permission-filtered hybrid search (`platform_db.retrieval`). If there
is no generation yet, or the embedding server is down, it falls back to
keyword search and says so (`keyword_only`), rather than failing the run.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from platform_db.index import IndexStore
from platform_db.retrieval import KnowledgeRetriever, SearchResult

from .embeddings import Embeddings, EmbeddingsUnavailable

log = logging.getLogger(__name__)


class KnowledgeSearch:
    def __init__(
        self,
        retriever: KnowledgeRetriever,
        index: IndexStore,
        models: Mapping[str, Embeddings],
    ) -> None:
        self.retriever, self.index, self.models = retriever, index, dict(models)

    async def search(
        self,
        tenant_id: str,
        *,
        principal_id: str,
        query: str,
        source_ids: Sequence[str] | None = None,
        top_k: int = 8,
    ) -> SearchResult:
        generation = await self.index.active(tenant_id)
        vector = None
        embeddings = self.models.get(generation.model) if generation else None
        if embeddings is not None:
            try:
                vector = await embeddings.embed_query(query)
            except EmbeddingsUnavailable as exc:
                log.warning("knowledge search falls back to keywords: %s", exc)
        result = await self.retriever.search(
            tenant_id,
            principal_id=principal_id,
            query=query,
            query_vector=vector,
            generation=generation if vector is not None else None,
            source_ids=source_ids,
            top_k=top_k,
        )
        if result.dropped:
            log.error(
                "knowledge search: the second permission check dropped %d results", result.dropped
            )
        return result
