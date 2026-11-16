"""Permission-filtered hybrid retrieval over knowledge (ADR 0008 §5, #80, acceptance #28).

* **Hybrid:** a vector search (pgvector HNSW, cosine distance, in the tenant's
  active index generation) and a keyword search (PostgreSQL full-text,
  `websearch_to_tsquery`), merged with Reciprocal Rank Fusion (k = 60).
* **Filtered inside the query:** both searches only ever consider chunks of
  the *active, ready* version of a *live* source the caller may read (its
  access list holds the caller or `*`), within the tenant (RLS). Because the
  filter is part of the query, a forbidden chunk can't take a place in the
  candidate list, however close it is. `hnsw.iterative_scan = relaxed_order`
  lets the index keep scanning until enough permitted rows are found.
* **Checked again in code:** `authorize()` re-reads the access lists of the
  sources behind the results, in a separate statement, and drops anything the
  caller may not read, before results can reach a model. If the query and the
  check ever disagree, that's a bug, and it's counted (`dropped`).
* **Knowledge only.** Memory is a separate domain with its own store, tables
  and rules; nothing here reads it.
* **Citations:** every hit names its source, version and chunk.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .database import Database
from .index import DIMENSIONS, Generation, vector_literal
from .knowledge import EVERYONE

RRF_K = 60


@dataclass(frozen=True)
class Hit:
    source_id: str
    source_name: str
    version: int
    source_key: str | None
    chunk_index: int
    text: str
    heading_path: tuple[str, ...]
    page: int | None
    score: float
    vector_rank: int | None = None
    keyword_rank: int | None = None

    @property
    def citation(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_key": self.source_key,
            "source_name": self.source_name,
            "version": self.version,
            "chunk_index": self.chunk_index,
            "page": self.page,
        }


@dataclass
class SearchResult:
    hits: list[Hit] = field(default_factory=list)
    keyword_only: bool = False  # no vector search was possible (no generation or embedding)
    dropped: int = 0  # results the second check removed: should always be 0

    @property
    def citations(self) -> list[dict[str, Any]]:
        return [h.citation for h in self.hits]


def _readers(principal_id: str) -> list[str]:
    if not principal_id or principal_id == EVERYONE:
        raise ValueError("a search needs the caller's principal ID")
    return [principal_id, EVERYONE]


def _sources(source_ids: Sequence[str] | None) -> list[str] | None:
    """Source IDs or keys, normalised (a UUID in any case matches its ID)."""
    if source_ids is None:
        return None
    out = []
    for s in source_ids:
        try:
            out.append(str(uuid.UUID(str(s))))
        except ValueError:
            out.append(str(s))  # a key; an unknown one matches nothing
    return out


# The chunks a caller may retrieve: active, ready versions of live sources whose
# access list includes them, optionally limited to some sources. $1 = readers,
# $2 = source IDs or NULL. Joined by every search below.
_PERMITTED = """
    permitted AS (
        SELECT s.id, s.key, s.name, s.active_version
        FROM knowledge_sources s
        JOIN knowledge_versions v ON v.tenant_id = s.tenant_id AND v.source_id = s.id
             AND v.version = s.active_version AND v.status = 'ready'
        WHERE s.status = 'active' AND s.allowed_principals && $1::text[]
          AND ($2::text[] IS NULL OR s.id::text = ANY($2::text[]) OR s.key = ANY($2::text[]))
    )
"""


class KnowledgeRetriever:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def search(
        self,
        tenant_id: str,
        *,
        principal_id: str,
        query: str,
        query_vector: Sequence[float] | None = None,
        generation: Generation | None = None,
        source_ids: Sequence[str] | None = None,
        top_k: int = 8,
        candidates: int = 50,
    ) -> SearchResult:
        """The best `top_k` chunks for `query` that `principal_id` may read."""
        readers, sources = _readers(principal_id), _sources(source_ids)
        if top_k <= 0 or (sources is not None and not sources):
            return SearchResult()
        use_vectors = query_vector is not None and generation is not None
        if use_vectors:
            assert generation is not None and query_vector is not None  # noqa: S101 - narrowed
            if (
                generation.dimensions not in DIMENSIONS
                or len(query_vector) != generation.dimensions
            ):
                raise ValueError("the query vector doesn't match the generation")
        candidates = max(candidates, top_k)
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            await conn.execute(f"SET LOCAL hnsw.ef_search = {min(1000, max(40, candidates))}")
            rows = await conn.fetch(
                self._sql(generation.dimensions if use_vectors else None, candidates),
                readers,
                sources,
                query,
                candidates,
                top_k,
                *(
                    [generation.id, vector_literal(query_vector)]  # type: ignore[union-attr, arg-type]
                    if use_vectors
                    else []
                ),
            )
        hits = [
            Hit(
                str(r["source_id"]),
                r["name"],
                r["version"],
                r["key"],
                r["chunk_index"],
                r["text"],
                tuple(r["heading_path"]),
                r["page"],
                float(r["score"]),
                r["vector_rank"],
                r["keyword_rank"],
            )
            for r in rows
        ]
        result = SearchResult(hits, keyword_only=not use_vectors)
        return await self.authorize(tenant_id, principal_id, result)

    @staticmethod
    def _sql(dimensions: int | None, candidates: int = 50) -> str:
        # $3 query text, $4 candidates per list, $5 top_k, $6 generation, $7 query vector.
        if dimensions is not None and dimensions not in DIMENSIONS:
            raise ValueError(f"unsupported vector size {dimensions}")
        # A literal LIMIT, not a parameter: with `LIMIT $n` the planner can't see the
        # limit is small, and never picks the HNSW index.
        candidates = int(candidates)
        vector = (
            f"""
            vector_hits AS (
                -- ORDER BY distance LIMIT directly on the table, so pgvector can use
                -- the HNSW index; iterative scanning applies the permission filter.
                SELECT source_id, version, chunk_index,
                       row_number() OVER (ORDER BY distance) AS rank
                FROM (
                    SELECT e.source_id, e.version, e.chunk_index,
                           e.embedding::vector({dimensions}) <=> $7::vector({dimensions})
                               AS distance
                    FROM knowledge_embeddings e
                    WHERE e.generation_id = $6::uuid AND e.dimensions = {dimensions}
                      -- The permission rule of `permitted`, against the sources table
                      -- directly (a CTE used twice is materialised, and hides it from
                      -- the planner). The final join re-checks the version is ready.
                      AND (e.source_id, e.version) IN (
                          SELECT s.id, s.active_version FROM knowledge_sources s
                          WHERE s.status = 'active' AND s.allowed_principals && $1::text[]
                            AND ($2::text[] IS NULL OR s.id::text = ANY($2::text[])
                                 OR s.key = ANY($2::text[])))
                    ORDER BY e.embedding::vector({dimensions}) <=> $7::vector({dimensions})
                    LIMIT {candidates}
                ) nearest
            ),"""  # noqa: S608 - only integers: the vector size (from DIMENSIONS) and the limit
            if dimensions is not None
            else """
            vector_hits AS (
                SELECT NULL::uuid AS source_id, NULL::int AS version, NULL::int AS chunk_index,
                       NULL::bigint AS rank
                WHERE false
            ),"""
        )
        return f"""
            WITH {_PERMITTED},
            {vector}
            keyword_hits AS (
                SELECT c.source_id, c.version, c.chunk_index,
                       row_number() OVER (ORDER BY ts_rank_cd(c.search, q) DESC,
                                          c.source_id, c.chunk_index) AS rank
                FROM knowledge_chunks c
                JOIN permitted p ON p.id = c.source_id AND p.active_version = c.version,
                     websearch_to_tsquery('english', $3) q
                WHERE c.search @@ q
                ORDER BY rank
                LIMIT $4
            ),
            fused AS (
                SELECT coalesce(v.source_id, k.source_id) AS source_id,
                       coalesce(v.version, k.version) AS version,
                       coalesce(v.chunk_index, k.chunk_index) AS chunk_index,
                       coalesce(1.0 / ({RRF_K} + v.rank), 0)
                         + coalesce(1.0 / ({RRF_K} + k.rank), 0) AS score,
                       v.rank AS vector_rank, k.rank AS keyword_rank
                FROM vector_hits v
                FULL OUTER JOIN keyword_hits k USING (source_id, version, chunk_index)
            )
            SELECT f.source_id, p.name, f.version, p.key, f.chunk_index, c.text, c.heading_path,
                   c.page,
                   f.score, f.vector_rank, f.keyword_rank
            FROM fused f
            JOIN permitted p ON p.id = f.source_id AND p.active_version = f.version
            JOIN knowledge_chunks c ON c.source_id = f.source_id AND c.version = f.version
                 AND c.chunk_index = f.chunk_index
            ORDER BY f.score DESC, f.source_id, f.chunk_index
            LIMIT $5
        """  # noqa: S608 - only the vector size (an int from DIMENSIONS) is interpolated

    async def authorize(
        self, tenant_id: str, principal_id: str, result: SearchResult
    ) -> SearchResult:
        """The second check: keep only hits from sources the caller may read right now."""
        if not result.hits:
            return result
        readers = set(_readers(principal_id))
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                "SELECT id, allowed_principals, active_version, status FROM knowledge_sources"
                " WHERE id = ANY($1::uuid[])",
                list({h.source_id for h in result.hits}),
            )
        allowed = {
            str(r["id"]): r["active_version"]
            for r in rows
            if r["status"] == "active" and readers & set(r["allowed_principals"])
        }
        kept = [h for h in result.hits if allowed.get(h.source_id) == h.version]
        return SearchResult(
            kept,
            keyword_only=result.keyword_only,
            dropped=result.dropped + len(result.hits) - len(kept),
        )
