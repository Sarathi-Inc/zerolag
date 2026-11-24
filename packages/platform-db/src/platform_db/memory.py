"""Agent memory: the data layer (technical guide §12 memory rules, #77).

Memories are small, explicit facts and preferences, never transcripts:

* **Owner scope:** a memory belongs to a tenant, is about one principal (user or
  service), and is usable by one agent. Reads are always scoped to all three,
  and to the categories the caller permits.
* **Policy-checked writes:** only categories in the agent's memory policy can
  be written. The policy's `retention_days` sets each memory's expiry.
* **Provenance:** every memory records its source (agent, user or import), the
  run and node that wrote it, and a confidence.
* **Exactly-once agent writes:** a write with an `operation_id` is recorded
  once, however often a retried activity repeats it (ADR 0008).
* **Confirmation:** a consequential write can be stored as pending; it isn't
  returned to agents until the user confirms it.
* **Users stay in control:** they can list, correct, confirm and delete their
  memories (the API arrives in phase 10; this is the data layer).
* **Expiry:** `expire()` deletes memories past their retention, tenant by tenant.

Everything runs inside the tenant's transaction (`Database.tenant`), so
row-level security applies on top of these checks (ADR 0007).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .database import Database, TenantUnavailable

MAX_CONTENT = 2000  # a fact or a preference, not a transcript
CATEGORY = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
SOURCES = ("agent", "user", "import")

_COLUMNS = (
    "id, tenant_id, principal_id, agent_id, category, content, source, execution_id, "
    "node_id, operation_id, confidence, status, created_at, updated_at, corrected_at, "
    "expires_at"
)

# What an agent may recall ($1 principal, $2 agent, $3 categories, $4 how many newest):
# the same filters as `read`, before anything is ranked.
_RECALLABLE = f"""
    SELECT {_COLUMNS} FROM memories
    WHERE principal_id = $1 AND agent_id = $2 AND category = ANY($3::text[])
      AND status = 'active' AND expires_at > now()
    ORDER BY created_at DESC, id DESC
    LIMIT $4
"""  # noqa: S608 - constant column names


@dataclass(frozen=True)
class Embedded:
    """A memory's content as a vector: which model made it, and from which text (#220)."""

    model: str
    content_sha256: str
    vector: tuple[float, ...]


def content_sha256(content: str) -> str:
    import hashlib

    return hashlib.sha256(content.encode()).hexdigest()


def _vector(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


async def _store_embeddings(conn: Any, vectors: Sequence[tuple[str, Embedded]]) -> None:
    if not vectors:
        return
    await conn.executemany(
        """
        INSERT INTO memory_embeddings (tenant_id, memory_id, model, dimensions,
            content_sha256, embedding)
        VALUES (app_tenant(), $1::uuid, $2, $3, $4, $5::vector)
        ON CONFLICT (tenant_id, memory_id, model) DO UPDATE SET
            dimensions = EXCLUDED.dimensions, content_sha256 = EXCLUDED.content_sha256,
            embedding = EXCLUDED.embedding, created_at = now()
        """,
        [(mid, e.model, len(e.vector), e.content_sha256, _vector(e.vector)) for mid, e in vectors],
    )


class MemoryStoreError(Exception):
    """Base class for memory errors."""


class CategoryNotAllowed(MemoryStoreError):
    """The category isn't in the agent's memory policy."""


class MemoryNotFound(MemoryStoreError):
    """No such memory for this principal (it may belong to someone else)."""


@dataclass(frozen=True)
class Memory:
    id: str
    tenant_id: str
    principal_id: str
    agent_id: str
    category: str
    content: str
    source: str
    execution_id: str | None
    node_id: str | None
    operation_id: str | None
    confidence: float | None
    status: str
    created_at: datetime
    updated_at: datetime
    corrected_at: datetime | None
    expires_at: datetime


def _memory(row: Any) -> Memory:
    data = dict(row)
    data["id"], data["tenant_id"] = str(data["id"]), str(data["tenant_id"])
    return Memory(**data)


def _check_content(content: str) -> str:
    content = content.strip()
    if not content:
        raise ValueError("a memory needs content")
    if len(content) > MAX_CONTENT:
        raise ValueError(f"a memory is at most {MAX_CONTENT} characters (facts, not transcripts)")
    return content


class MemoryStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def write(
        self,
        tenant_id: str,
        *,
        principal_id: str,
        agent_id: str,
        category: str,
        content: str,
        allowed_categories: Collection[str],
        retention_days: int,
        source: str = "agent",
        execution_id: str | None = None,
        node_id: str | None = None,
        operation_id: str | None = None,
        confidence: float | None = None,
        needs_confirmation: bool = False,
        embedding: Embedded | None = None,
    ) -> Memory:
        """Store a memory, if the agent's policy allows its category.

        With an `embedding` of its content (#220), the vector is stored in the same
        transaction; without one (the embedding server was down), recall embeds it later.

        With an `operation_id`, a repeated write returns the memory stored the
        first time instead of storing a second one.
        """
        if category not in allowed_categories:
            raise CategoryNotAllowed(f"category '{category}' isn't in the memory policy")
        if not CATEGORY.match(category):
            raise CategoryNotAllowed(f"invalid category '{category}'")
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}")
        if retention_days <= 0:
            raise ValueError("retention_days must be positive")
        if confidence is not None and not 0 <= confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        content = _check_content(content)
        status = "pending_confirmation" if needs_confirmation else "active"
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                INSERT INTO memories (tenant_id, principal_id, agent_id, category, content,
                    source, execution_id, node_id, operation_id, confidence, status, expires_at)
                VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
                        now() + make_interval(days => $11))
                ON CONFLICT (tenant_id, operation_id) DO NOTHING
                RETURNING {_COLUMNS}
                """,  # noqa: S608 - only constant column names are interpolated
                principal_id,
                agent_id,
                category,
                content,
                source,
                execution_id,
                node_id,
                operation_id,
                confidence,
                status,
                retention_days,
            )
            if row is None:  # the same operation already wrote it
                row = await conn.fetchrow(
                    f"SELECT {_COLUMNS} FROM memories WHERE operation_id = $1",  # noqa: S608
                    operation_id,
                )
            if embedding is not None and embedding.content_sha256 == content_sha256(row["content"]):
                await _store_embeddings(conn, [(str(row["id"]), embedding)])
        return _memory(row)

    # --- recall by meaning (#220) -----------------------------------------------------------

    async def unembedded(
        self,
        tenant_id: str,
        *,
        principal_id: str,
        agent_id: str,
        categories: Collection[str],
        model: str,
        candidates: int = 200,
    ) -> list[tuple[str, str]]:
        """The (id, content) of recallable memories with no current vector for `model`:
        never embedded, or corrected since. Recall embeds these before ranking."""
        if not categories:
            return []
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"""
                WITH c AS ({_RECALLABLE})
                SELECT c.id, c.content FROM c
                LEFT JOIN memory_embeddings e
                  ON e.memory_id = c.id AND e.model = $5
                 AND e.content_sha256 = encode(sha256(convert_to(c.content, 'UTF8')), 'hex')
                WHERE e.memory_id IS NULL
                """,  # noqa: S608 - constant SQL
                principal_id,
                agent_id,
                list(categories),
                candidates,
                model,
            )
        return [(str(r["id"]), r["content"]) for r in rows]

    async def store_embeddings(
        self, tenant_id: str, vectors: Sequence[tuple[str, Embedded]]
    ) -> None:
        """Store (or replace) memories' vectors."""
        async with self.db.tenant(tenant_id) as conn:
            await _store_embeddings(conn, vectors)

    async def recall(
        self,
        tenant_id: str,
        *,
        principal_id: str,
        agent_id: str,
        categories: Collection[str],
        model: str,
        query_vector: Sequence[float],
        limit: int = 20,
        candidates: int = 200,
    ) -> list[tuple[Memory, float]]:
        """The `limit` recallable memories closest in meaning to the query, with their
        cosine similarity. The same filters as `read`, applied first; then exact ranking
        over the (newest `candidates`) memories that have a current vector."""
        if limit <= 0 or not categories:
            return []
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"""
                WITH c AS ({_RECALLABLE})
                SELECT c.*, 1 - (e.embedding <=> $6::vector) AS similarity FROM c
                JOIN memory_embeddings e
                  ON e.memory_id = c.id AND e.model = $5 AND e.dimensions = $7
                 AND e.content_sha256 = encode(sha256(convert_to(c.content, 'UTF8')), 'hex')
                ORDER BY e.embedding <=> $6::vector, c.created_at DESC
                LIMIT $8
                """,  # noqa: S608 - constant SQL
                principal_id,
                agent_id,
                list(categories),
                candidates,
                model,
                _vector(query_vector),
                len(query_vector),
                limit,
            )
        out = []
        for r in rows:
            data = dict(r)
            similarity = float(data.pop("similarity"))
            out.append((_memory(data), similarity))
        return out

    async def read(
        self,
        tenant_id: str,
        *,
        principal_id: str,
        agent_id: str,
        categories: Collection[str],
        limit: int = 20,
    ) -> list[Memory]:
        """What an agent may recall: active, unexpired, in permitted categories, newest first."""
        if limit <= 0 or not categories:
            return []
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"""
                SELECT {_COLUMNS} FROM memories
                WHERE principal_id = $1 AND agent_id = $2 AND category = ANY($3::text[])
                  AND status = 'active' AND expires_at > now()
                ORDER BY created_at DESC, id DESC
                LIMIT $4
                """,  # noqa: S608
                principal_id,
                agent_id,
                list(categories),
                limit,
            )
        return [_memory(r) for r in rows]

    async def list_memories(
        self, tenant_id: str, *, principal_id: str, agent_id: str | None = None
    ) -> list[Memory]:
        """Everything stored about a principal, pending ones included (for the user)."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"""
                SELECT {_COLUMNS} FROM memories
                WHERE principal_id = $1 AND ($2::text IS NULL OR agent_id = $2)
                ORDER BY created_at DESC, id DESC
                """,  # noqa: S608
                principal_id,
                agent_id,
            )
        return [_memory(r) for r in rows]

    async def correct(
        self, tenant_id: str, *, principal_id: str, memory_id: str, content: str
    ) -> Memory:
        """The user corrects one of their memories. It becomes user-sourced and active."""
        content = _check_content(content)
        return await self._update(
            tenant_id,
            principal_id,
            memory_id,
            "content = $3, source = 'user', confidence = 1, status = 'active', "
            "corrected_at = now(), updated_at = now()",
            content,
        )

    async def confirm(self, tenant_id: str, *, principal_id: str, memory_id: str) -> Memory:
        """The user confirms a pending memory, so agents may use it."""
        return await self._update(
            tenant_id, principal_id, memory_id, "status = 'active', updated_at = now()"
        )

    async def _update(
        self, tenant_id: str, principal_id: str, memory_id: str, sets: str, *args: Any
    ) -> Memory:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                UPDATE memories SET {sets}
                WHERE id = $1::uuid AND principal_id = $2
                RETURNING {_COLUMNS}
                """,  # noqa: S608 - `sets` is a constant from this class
                _uuid(memory_id),
                principal_id,
                *args,
            )
        if row is None:
            raise MemoryNotFound(memory_id)
        return _memory(row)

    async def delete(self, tenant_id: str, *, principal_id: str, memory_id: str) -> None:
        async with self.db.tenant(tenant_id) as conn:
            status = await conn.execute(
                "DELETE FROM memories WHERE id = $1::uuid AND principal_id = $2",
                _uuid(memory_id),
                principal_id,
            )
        if status == "DELETE 0":
            raise MemoryNotFound(memory_id)

    async def delete_all(
        self, tenant_id: str, *, principal_id: str, agent_id: str | None = None
    ) -> int:
        """Forget everything about a principal (for one agent, or all). Returns the count."""
        async with self.db.tenant(tenant_id) as conn:
            status = await conn.execute(
                "DELETE FROM memories WHERE principal_id = $1"
                " AND ($2::text IS NULL OR agent_id = $2)",
                principal_id,
                agent_id,
            )
        return int(status.split()[-1])

    async def expire(self, *, batch_size: int = 1000) -> int:
        """Delete memories past their retention, in every tenant. Returns the count.

        Each tenant is handled in its own tenant transaction, so RLS applies to
        the deletes; only the tenant IDs come from the cross-tenant directory.
        """
        async with self.db.pool.acquire() as conn:
            tenants = [
                str(t) for t in await conn.fetchval("SELECT array(SELECT list_tenant_ids())")
            ]
        total = 0
        for tenant in tenants:
            try:
                total += await self._expire_tenant(tenant, batch_size)
            except TenantUnavailable:
                continue  # being deleted: tenant deletion removes everything
        return total

    async def _expire_tenant(self, tenant: str, batch_size: int) -> int:
        total = 0
        while True:
            async with self.db.tenant(tenant) as conn:
                status = await conn.execute(
                    """
                    DELETE FROM memories WHERE (tenant_id, id) IN (
                        SELECT tenant_id, id FROM memories WHERE expires_at <= now() LIMIT $1)
                    """,
                    batch_size,
                )
            deleted = int(status.split()[-1])
            total += deleted
            if deleted < batch_size:
                return total


def _uuid(value: str) -> str:
    import uuid

    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise MemoryNotFound(value) from None
