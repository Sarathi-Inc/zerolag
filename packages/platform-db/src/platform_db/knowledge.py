"""Knowledge sources and their ingestion status: the data layer (§12, ADR 0008, #78).

A **source** is a document a tenant adds, with an access list. Each upload is
a new **version**, which moves through the ingestion pipeline:

    queued → scanning → parsing → chunking → embedding → indexing → ready
       (any step) ──► failed                     deleting → deleted (#82)

Every status change is a compare-and-set, so a retried or duplicated step
can't move a version backwards or skip ahead. The source's `active_version`
changes only when a newer version becomes ready, in the same transaction, so a
failed or half-finished ingestion never replaces what retrieval serves.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .database import Database

PIPELINE = ("queued", "scanning", "parsing", "chunking", "embedding", "indexing", "ready")
STATUSES = (*PIPELINE, "failed", "deleting", "deleted")
EVERYONE = "*"  # in allowed_principals: everyone in the tenant


class KnowledgeError(Exception):
    """Base class for knowledge errors."""


class SourceNotFound(KnowledgeError):
    pass


class StatusConflict(KnowledgeError):
    """The version isn't in the status the change expected (another worker moved it?)."""


@dataclass(frozen=True)
class Source:
    tenant_id: str
    id: str
    name: str
    allowed_principals: tuple[str, ...]
    created_by: str
    key: str | None
    active_version: int | None
    status: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Version:
    tenant_id: str
    source_id: str
    version: int
    object_key: str
    sha256: str
    size_bytes: int
    media_type: str | None
    filename: str | None
    pipeline_version: str
    status: str
    error: dict[str, Any] | None
    quarantined: bool
    chunk_count: int | None
    created_at: datetime
    updated_at: datetime
    ready_at: datetime | None


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str
    heading_path: tuple[str, ...] = ()
    page: int | None = None
    token_count: int = 0


_SOURCE = (
    "tenant_id, id, name, allowed_principals, created_by, key, active_version, status, "
    "created_at, updated_at"
)
_VERSION = (
    "tenant_id, source_id, version, object_key, sha256, size_bytes, media_type, filename, "
    "pipeline_version, status, error, quarantined, chunk_count, created_at, updated_at, ready_at"
)


def _source(row: Any) -> Source:
    data = dict(row)
    data["tenant_id"], data["id"] = str(data["tenant_id"]), str(data["id"])
    data["allowed_principals"] = tuple(data["allowed_principals"])
    return Source(**data)


def _version(row: Any) -> Version:
    data = dict(row)
    data["tenant_id"], data["source_id"] = str(data["tenant_id"]), str(data["source_id"])
    if data["error"] is not None:
        data["error"] = json.loads(data["error"])
    return Version(**data)


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise SourceNotFound(value) from None


def object_key(tenant_id: str, source_id: str, version: int) -> str:
    """Where a version's original file lives: always under its tenant's prefix (#68)."""
    return f"tenants/{tenant_id}/knowledge/{source_id}/v{version}/original"


class KnowledgeStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # --- sources --------------------------------------------------------------------

    async def create_source(
        self,
        tenant_id: str,
        *,
        name: str,
        created_by: str,
        allowed_principals: Sequence[str],
        key: str | None = None,
    ) -> Source:
        """`key` is an optional stable name, unique in the tenant, that specs can use."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                INSERT INTO knowledge_sources (tenant_id, name, created_by, allowed_principals, key)
                VALUES (app_tenant(), $1, $2, $3, $4) RETURNING {_SOURCE}
                """,  # noqa: S608 - constant column names
                name,
                created_by,
                list(dict.fromkeys(allowed_principals)),
                key,
            )
        return _source(row)

    async def get_source(self, tenant_id: str, source_id: str) -> Source:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"SELECT {_SOURCE} FROM knowledge_sources WHERE id = $1::uuid",  # noqa: S608
                _uuid(source_id),
            )
        if row is None:
            raise SourceNotFound(source_id)
        return _source(row)

    async def list_sources(self, tenant_id: str, *, readable_by: str | None = None) -> list[Source]:
        """Live sources (not being deleted). `readable_by`: only those a principal may
        read, as retrieval decides (their ID or everyone); None: all (for admins)."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"""SELECT {_SOURCE} FROM knowledge_sources
                    WHERE status = 'active'
                      AND ($1::text IS NULL OR allowed_principals && ARRAY[$1, '{EVERYONE}'])
                    ORDER BY created_at DESC, id DESC""",  # noqa: S608 - constants
                readable_by,
            )
        return [_source(r) for r in rows]

    async def mark_deleting(self, tenant_id: str, source_id: str) -> Source:
        """Stop serving a source at once; its deletion workflow removes the rest."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""UPDATE knowledge_sources SET status = 'deleting', updated_at = now()
                    WHERE id = $1::uuid AND status <> 'deleted' RETURNING {_SOURCE}""",  # noqa: S608
                _uuid(source_id),
            )
        if row is None:
            raise SourceNotFound(source_id)
        return _source(row)

    async def versions(self, tenant_id: str, source_id: str, *, limit: int = 20) -> list[Version]:
        """A source's versions, newest first."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"""SELECT {_VERSION} FROM knowledge_versions WHERE source_id = $1::uuid
                    ORDER BY version DESC LIMIT $2""",  # noqa: S608
                _uuid(source_id),
                limit,
            )
        return [_version(r) for r in rows]

    async def set_access(
        self, tenant_id: str, source_id: str, allowed_principals: Sequence[str]
    ) -> Source:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                UPDATE knowledge_sources SET allowed_principals = $2, updated_at = now()
                WHERE id = $1::uuid RETURNING {_SOURCE}
                """,  # noqa: S608
                _uuid(source_id),
                list(dict.fromkeys(allowed_principals)),
            )
        if row is None:
            raise SourceNotFound(source_id)
        return _source(row)

    # --- versions -------------------------------------------------------------------

    async def add_version(
        self,
        tenant_id: str,
        source_id: str,
        *,
        sha256: str,
        size_bytes: int,
        pipeline_version: str,
        media_type: str | None = None,
        filename: str | None = None,
    ) -> tuple[Version, bool]:
        """Record a new upload as the next version, queued for ingestion.

        Uploading the same bytes again for the same pipeline returns the latest
        version that isn't failed instead (`created` is False), so a retried
        upload doesn't ingest twice.
        """
        source_id = _uuid(source_id)
        async with self.db.tenant(tenant_id) as conn:
            # Lock the source row, so concurrent uploads get distinct version numbers.
            locked = await conn.fetchval(
                "SELECT id FROM knowledge_sources WHERE id = $1::uuid AND status = 'active'"
                " FOR UPDATE",
                source_id,
            )
            if locked is None:
                raise SourceNotFound(source_id)
            same = await conn.fetchrow(
                f"""
                SELECT {_VERSION} FROM knowledge_versions
                WHERE source_id = $1::uuid AND sha256 = $2 AND pipeline_version = $3
                  AND status NOT IN ('failed', 'deleting', 'deleted')
                ORDER BY version DESC LIMIT 1
                """,  # noqa: S608
                source_id,
                sha256,
                pipeline_version,
            )
            if same is not None:
                return _version(same), False
            number = await conn.fetchval(
                "SELECT coalesce(max(version), 0) + 1 FROM knowledge_versions"
                " WHERE source_id = $1::uuid",
                source_id,
            )
            row = await conn.fetchrow(
                f"""
                INSERT INTO knowledge_versions (tenant_id, source_id, version, object_key,
                    sha256, size_bytes, media_type, filename, pipeline_version)
                VALUES (app_tenant(), $1::uuid, $2, $3, $4, $5, $6, $7, $8)
                RETURNING {_VERSION}
                """,  # noqa: S608
                source_id,
                number,
                object_key(tenant_id, source_id, number),
                sha256,
                size_bytes,
                media_type,
                filename,
                pipeline_version,
            )
        return _version(row), True

    async def get_version(self, tenant_id: str, source_id: str, version: int) -> Version:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""SELECT {_VERSION} FROM knowledge_versions
                    WHERE source_id = $1::uuid AND version = $2""",  # noqa: S608
                _uuid(source_id),
                version,
            )
        if row is None:
            raise SourceNotFound(f"{source_id} v{version}")
        return _version(row)

    async def advance(
        self,
        tenant_id: str,
        source_id: str,
        version: int,
        *,
        expected: Sequence[str],
        new: str,
    ) -> Version:
        """Compare-and-set the version's status from one of `expected` to `new`."""
        if new not in STATUSES:
            raise ValueError(f"unknown status {new!r}")
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                UPDATE knowledge_versions SET status = $4, updated_at = now()
                WHERE source_id = $1::uuid AND version = $2 AND status = ANY($3::text[])
                RETURNING {_VERSION}
                """,  # noqa: S608
                _uuid(source_id),
                version,
                list(expected),
                new,
            )
            if row is None:
                current = await conn.fetchval(
                    "SELECT status FROM knowledge_versions WHERE source_id = $1::uuid"
                    " AND version = $2",
                    _uuid(source_id),
                    version,
                )
                raise StatusConflict(
                    f"v{version} is {current or 'missing'}, not {' or '.join(expected)}"
                )
        return _version(row)

    async def fail(
        self,
        tenant_id: str,
        source_id: str,
        version: int,
        *,
        reason: str,
        detail: str = "",
        quarantine: bool = False,
    ) -> Version:
        """Mark a version failed (from any pipeline status). Ready versions stay ready."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                UPDATE knowledge_versions
                SET status = 'failed', error = $3, quarantined = quarantined OR $4,
                    updated_at = now()
                WHERE source_id = $1::uuid AND version = $2
                  AND status = ANY($5::text[])
                RETURNING {_VERSION}
                """,  # noqa: S608
                _uuid(source_id),
                version,
                json.dumps({"reason": reason, "detail": detail[:500]}),
                quarantine,
                [s for s in PIPELINE if s != "ready"] + ["failed"],
            )
        if row is None:
            return await self.get_version(tenant_id, source_id, version)
        return _version(row)

    async def replace_chunks(
        self, tenant_id: str, source_id: str, version: int, chunks: Sequence[Chunk]
    ) -> None:
        """Store a version's chunks, replacing any from an earlier attempt."""
        source_id = _uuid(source_id)
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                "DELETE FROM knowledge_chunks WHERE source_id = $1::uuid AND version = $2",
                source_id,
                version,
            )
            await conn.executemany(
                """
                INSERT INTO knowledge_chunks (tenant_id, source_id, version, chunk_index, text,
                    heading_path, page, token_count)
                VALUES (app_tenant(), $1::uuid, $2, $3, $4, $5, $6, $7)
                """,
                [
                    (
                        source_id,
                        version,
                        c.index,
                        c.text,
                        list(c.heading_path),
                        c.page,
                        c.token_count,
                    )
                    for c in chunks
                ],
            )
            await conn.execute(
                "UPDATE knowledge_versions SET chunk_count = $3, updated_at = now()"
                " WHERE source_id = $1::uuid AND version = $2",
                source_id,
                version,
                len(chunks),
            )

    async def chunks(self, tenant_id: str, source_id: str, version: int) -> list[Chunk]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """
                SELECT chunk_index, text, heading_path, page, token_count FROM knowledge_chunks
                WHERE source_id = $1::uuid AND version = $2 ORDER BY chunk_index
                """,
                _uuid(source_id),
                version,
            )
        return [
            Chunk(
                r["chunk_index"], r["text"], tuple(r["heading_path"]), r["page"], r["token_count"]
            )
            for r in rows
        ]

    async def mark_ready(self, tenant_id: str, source_id: str, version: int) -> Version:
        """`indexing` → `ready`, and make it the source's active version, atomically.

        An older version finishing after a newer one never takes over.
        """
        source_id = _uuid(source_id)
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                UPDATE knowledge_versions SET status = 'ready', ready_at = now(),
                    updated_at = now()
                WHERE source_id = $1::uuid AND version = $2 AND status = 'indexing'
                RETURNING {_VERSION}
                """,  # noqa: S608
                source_id,
                version,
            )
            if row is None:
                current = await self.get_version(tenant_id, source_id, version)
                if current.status == "ready":
                    return current  # a retried step
                raise StatusConflict(f"v{version} is {current.status}, not indexing")
            await conn.execute(
                """
                UPDATE knowledge_sources SET active_version = $2, updated_at = now()
                WHERE id = $1::uuid AND (active_version IS NULL OR active_version < $2)
                """,
                source_id,
                version,
            )
        return _version(row)
