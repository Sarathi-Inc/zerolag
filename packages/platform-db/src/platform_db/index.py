"""Index generations and chunk embeddings: the data layer (ADR 0008 §4, #79).

A **generation** is one way of embedding a tenant's knowledge: a model, its
vector size, and the chunker version whose chunks it embeds. Each tenant has
at most one **active** generation, which retrieval reads. Changing the model:

1. `start_generation()` creates a **building** generation beside the active one.
2. Re-embedding fills it (`missing_chunks()` → `store_embeddings()`), while new
   uploads are embedded into both generations, so nothing is missed.
3. `activate()` switches in one transaction: the old generation is **retired**,
   not deleted, so switching back (`activate(old_id)`) is just as quick.
4. `drop()` deletes a retired generation and its vectors once it's no longer needed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .database import Database
from .knowledge import _uuid

DIMENSIONS = (768, 1024)  # sizes with a vector index (migration 0006)


class GenerationError(Exception):
    pass


class GenerationNotFound(GenerationError):
    pass


class IncompleteGeneration(GenerationError):
    """Switching to a generation that's missing embeddings for some chunks."""


@dataclass(frozen=True)
class Generation:
    tenant_id: str
    id: str
    model: str
    dimensions: int
    chunker_version: str
    status: str
    created_at: datetime
    activated_at: datetime | None
    retired_at: datetime | None


@dataclass(frozen=True)
class PendingChunk:
    source_id: str
    version: int
    chunk_index: int
    text: str
    heading_path: tuple[str, ...]


_COLUMNS = (
    "tenant_id, id, model, dimensions, chunker_version, status, created_at, activated_at, "
    "retired_at"
)

# Chunks retrieval would serve: the active version of each live source, made by
# the generation's chunker (its pipeline version names the chunker).
_SERVED_FROM = """
    knowledge_chunks c
    JOIN knowledge_versions v USING (tenant_id, source_id, version)
    JOIN knowledge_sources s ON s.tenant_id = c.tenant_id AND s.id = c.source_id
         AND s.active_version = c.version AND s.status = 'active'
"""
_SERVED_WHERE = "v.status = 'ready' AND v.pipeline_version LIKE '%+' || $2"
_EMBEDDING_OF_C = """
    e.tenant_id = c.tenant_id AND e.generation_id = $1::uuid AND e.source_id = c.source_id
    AND e.version = c.version AND e.chunk_index = c.chunk_index
"""


def _generation(row: Any) -> Generation:
    data = dict(row)
    data["tenant_id"], data["id"] = str(data["tenant_id"]), str(data["id"])
    return Generation(**data)


def vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


class IndexStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def generations(self, tenant_id: str) -> list[Generation]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM index_generations ORDER BY created_at"  # noqa: S608
            )
        return [_generation(r) for r in rows]

    async def get(self, tenant_id: str, generation_id: str) -> Generation:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM index_generations WHERE id = $1::uuid",  # noqa: S608
                _gen_uuid(generation_id),
            )
        if row is None:
            raise GenerationNotFound(generation_id)
        return _generation(row)

    async def active(self, tenant_id: str) -> Generation | None:
        return next((g for g in await self.generations(tenant_id) if g.status == "active"), None)

    async def targets(self, tenant_id: str) -> list[Generation]:
        """Generations new chunks must be embedded into: the active one and any being built."""
        return [g for g in await self.generations(tenant_id) if g.status in ("active", "building")]

    async def ensure_active(
        self, tenant_id: str, *, model: str, dimensions: int, chunker_version: str
    ) -> Generation:
        """The tenant's active generation; a tenant's first upload creates it."""
        _check_dimensions(dimensions)
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                INSERT INTO index_generations (tenant_id, model, dimensions, chunker_version,
                    status, activated_at)
                VALUES (app_tenant(), $1, $2, $3, 'active', now())
                ON CONFLICT (tenant_id) WHERE status = 'active' DO NOTHING
                RETURNING {_COLUMNS}
                """,  # noqa: S608
                model,
                dimensions,
                chunker_version,
            )
            if row is None:  # there already is one
                row = await conn.fetchrow(
                    f"SELECT {_COLUMNS} FROM index_generations WHERE status = 'active'"  # noqa: S608
                )
        return _generation(row)

    async def start_generation(
        self, tenant_id: str, *, model: str, dimensions: int, chunker_version: str
    ) -> Generation:
        """A new generation to build beside the active one (or the same one, if already started)."""
        _check_dimensions(dimensions)
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                SELECT {_COLUMNS} FROM index_generations
                WHERE status = 'building' AND model = $1 AND dimensions = $2
                  AND chunker_version = $3
                """,  # noqa: S608
                model,
                dimensions,
                chunker_version,
            )
            if row is None:
                row = await conn.fetchrow(
                    f"""
                    INSERT INTO index_generations (tenant_id, model, dimensions, chunker_version)
                    VALUES (app_tenant(), $1, $2, $3) RETURNING {_COLUMNS}
                    """,  # noqa: S608
                    model,
                    dimensions,
                    chunker_version,
                )
        return _generation(row)

    async def store_embeddings(
        self,
        tenant_id: str,
        generation: Generation,
        source_id: str,
        version: int,
        vectors: Sequence[tuple[int, Sequence[float]]],
    ) -> None:
        """Store (or replace) vectors for chunks of one version, in one generation."""
        for _, vector in vectors:
            if len(vector) != generation.dimensions:
                raise ValueError(
                    f"{generation.model} vectors have {generation.dimensions} dimensions,"
                    f" not {len(vector)}"
                )
        async with self.db.tenant(tenant_id) as conn:
            await conn.executemany(
                """
                INSERT INTO knowledge_embeddings (tenant_id, generation_id, source_id, version,
                    chunk_index, dimensions, embedding)
                VALUES (app_tenant(), $1::uuid, $2::uuid, $3, $4, $5, $6::vector)
                ON CONFLICT (tenant_id, generation_id, source_id, version, chunk_index)
                DO UPDATE SET embedding = EXCLUDED.embedding
                """,
                [
                    (
                        generation.id,
                        _uuid(source_id),
                        version,
                        index,
                        generation.dimensions,
                        vector_literal(vector),
                    )
                    for index, vector in vectors
                ],
            )

    async def missing_chunks(
        self, tenant_id: str, generation: Generation, *, limit: int = 64
    ) -> list[PendingChunk]:
        """Served chunks this generation has no vector for yet, in a stable order."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"""
                SELECT c.source_id, c.version, c.chunk_index, c.text, c.heading_path
                FROM {_SERVED_FROM}
                WHERE {_SERVED_WHERE}
                  AND NOT EXISTS (SELECT 1 FROM knowledge_embeddings e WHERE {_EMBEDDING_OF_C})
                ORDER BY c.source_id, c.version, c.chunk_index
                LIMIT $3
                """,  # noqa: S608 - a constant fragment
                generation.id,
                generation.chunker_version,
                limit,
            )
        return [
            PendingChunk(
                str(r["source_id"]),
                r["version"],
                r["chunk_index"],
                r["text"],
                tuple(r["heading_path"]),
            )
            for r in rows
        ]

    async def coverage(self, tenant_id: str, generation: Generation) -> tuple[int, int]:
        """(served chunks with a vector in this generation, served chunks)."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                SELECT count(*) AS total, count(e.chunk_index) AS embedded
                FROM {_SERVED_FROM}
                LEFT JOIN knowledge_embeddings e ON {_EMBEDDING_OF_C}
                WHERE {_SERVED_WHERE}
                """,  # noqa: S608 - constant fragments
                generation.id,
                generation.chunker_version,
            )
        return row["embedded"], row["total"]

    async def activate(
        self, tenant_id: str, generation_id: str, *, require_complete: bool = True
    ) -> Generation:
        """Make a building or retired generation active, retiring the current one, atomically.

        This is both the cutover and the rollback. By default it refuses a
        generation that would leave some served chunks without a vector.
        """
        target = await self.get(tenant_id, generation_id)
        if target.status == "active":
            return target
        if require_complete:
            embedded, total = await self.coverage(tenant_id, target)
            if embedded < total:
                raise IncompleteGeneration(
                    f"generation {target.id} has vectors for {embedded} of {total} chunks"
                )
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                "UPDATE index_generations SET status = 'retired', retired_at = now()"
                " WHERE status = 'active'"
            )
            row = await conn.fetchrow(
                f"""
                UPDATE index_generations SET status = 'active', activated_at = now(),
                    retired_at = NULL
                WHERE id = $1::uuid AND status IN ('building', 'retired')
                RETURNING {_COLUMNS}
                """,  # noqa: S608
                target.id,
            )
            if row is None:
                raise GenerationError(f"generation {target.id} can't be activated")
        return _generation(row)

    async def drop(self, tenant_id: str, generation_id: str) -> None:
        """Delete a retired (or abandoned building) generation and its vectors."""
        target = await self.get(tenant_id, generation_id)
        if target.status == "active":
            raise GenerationError("the active generation can't be dropped")
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                "DELETE FROM knowledge_embeddings WHERE generation_id = $1::uuid", target.id
            )
            await conn.execute("DELETE FROM index_generations WHERE id = $1::uuid", target.id)


def _check_dimensions(dimensions: int) -> None:
    if dimensions not in DIMENSIONS:
        raise ValueError(f"supported vector sizes are {DIMENSIONS} (a new size needs a migration)")


def _gen_uuid(value: str) -> str:
    try:
        return _uuid(value)
    except Exception:
        raise GenerationNotFound(value) from None
