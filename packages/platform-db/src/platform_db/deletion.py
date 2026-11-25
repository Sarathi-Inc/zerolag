"""Deleting tenants and users, and retention: the database side (§12, §17, #82).

* **Every tenant-owned table is found from the database itself:** each table
  with a `tenant_id` column, ordered so that rows referencing others are
  deleted first. A table added by a later migration is covered without
  changing this code, and the verification counts rows in all of them.
* Deletes run in batches, each in the tenant's own transaction, so RLS keeps
  them inside the tenant.
* Object storage, Temporal and caches are handled by the worker
  (`agent_worker.deletion`), which calls this for the database part.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from .database import Database
from .knowledge import EVERYONE

_TABLES = """
SELECT c.relname FROM pg_class c
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
WHERE c.relnamespace = current_schema()::regnamespace AND c.relkind IN ('r', 'p')
"""
_REFERENCES = """
SELECT child.relname AS child, parent.relname AS parent
FROM pg_constraint k
JOIN pg_class child ON child.oid = k.conrelid
JOIN pg_class parent ON parent.oid = k.confrelid
WHERE k.contype = 'f' AND child.relnamespace = current_schema()::regnamespace
"""


async def tenant_tables(conn: Any) -> list[str]:
    """Tables with a `tenant_id`, referencing tables before the tables they reference."""
    tables = {r["relname"] for r in await conn.fetch(_TABLES)}
    refs: dict[str, set[str]] = {t: set() for t in tables}  # parent -> children
    for r in await conn.fetch(_REFERENCES):
        if r["child"] in tables and r["parent"] in tables and r["child"] != r["parent"]:
            refs[r["parent"]].add(r["child"])
    ordered: list[str] = []
    done: set[str] = set()

    def visit(table: str, path: frozenset[str]) -> None:
        if table in done:
            return
        if table in path:
            raise RuntimeError(f"tenant tables reference each other in a cycle at {table}")
        for child in sorted(refs[table]):
            visit(child, path | {table})
        done.add(table)
        ordered.append(table)

    for table in sorted(tables):
        visit(table, frozenset())
    return ordered


async def _delete_batches(
    conn_factory: Any, table: str, where: str, args: Sequence[Any], batch: int
) -> int:
    total = 0
    while True:
        async with conn_factory() as conn:
            status = await conn.execute(
                f'DELETE FROM "{table}" WHERE ctid IN '  # noqa: S608 - names from the catalog
                f'(SELECT ctid FROM "{table}" WHERE {where} LIMIT {int(batch)})',
                *args,
            )
        deleted = int(status.split()[-1])
        total += deleted
        if deleted < batch:
            return total


@dataclass(frozen=True)
class RetentionPolicy:
    """How long data that's no longer in use is kept (days). Memories have their own."""

    superseded_versions: int = 30  # older versions of a source, after a newer one is ready
    failed_versions: int = 30
    quarantined_versions: int = 90  # malware: kept longer, for review
    settled_operations: int = 90  # connector writes that are confirmed or failed


class Deletion:
    def __init__(self, db: Database, *, batch_size: int = 5000) -> None:
        self.db = db
        self.batch_size = batch_size

    # --- tenants -----------------------------------------------------------------------

    async def begin_tenant(self, tenant_id: str) -> None:
        """Mark the tenant `deleting`: from now on, `Database.tenant` refuses its work."""
        async with self.db.tenant(tenant_id, deleting=True) as conn:
            await conn.execute("SELECT begin_tenant_deletion()")

    async def expire_conversations(self, tenant_id: str) -> int:
        """Conversations past their tenant's retention (ADR 0020 §4); their messages go
        with them (ON DELETE CASCADE)."""
        async with self.db.tenant(tenant_id) as conn:
            return _count(await conn.execute(
                "DELETE FROM conversations WHERE tenant_id = app_tenant() AND expires_at < now()"
            ))  # fmt: skip

    async def delete_conversations_of(self, tenant_id: str, principal_id: str) -> int:
        """A forgotten person's conversations, and their transcripts."""
        async with self.db.tenant(tenant_id) as conn:
            return _count(await conn.execute(
                "DELETE FROM conversations WHERE tenant_id = app_tenant() AND owner_id = $1",
                principal_id,
            ))  # fmt: skip

    async def expire_push_configs(self, tenant_id: str) -> int:
        """A2A push configs past their time (#214), with their deliveries (CASCADE)."""
        async with self.db.tenant(tenant_id) as conn:
            return _count(await conn.execute(
                "DELETE FROM a2a_push_configs WHERE tenant_id = app_tenant() AND expires_at < now()"
            ))  # fmt: skip

    async def delete_push_configs_of(self, tenant_id: str, principal_id: str) -> int:
        """A forgotten person's push configs: the URLs and credentials they gave (#214)."""
        async with self.db.tenant(tenant_id) as conn:
            return _count(await conn.execute(
                "DELETE FROM a2a_push_configs WHERE tenant_id = app_tenant() AND owner_id = $1",
                principal_id,
            ))  # fmt: skip

    async def expired_files(self, tenant_id: str, limit: int = 500) -> list[str]:
        """Files past their time (ADR 0019 §8): unused uploads, and old runs' files."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                "SELECT id FROM files WHERE expires_at < now() ORDER BY expires_at LIMIT $1", limit
            )
        return [r["id"] for r in rows]

    async def uploads_of(self, tenant_id: str, principal_id: str) -> list[str]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                "SELECT id FROM files WHERE origin = 'upload' AND owner_id = $1", principal_id
            )
        return [r["id"] for r in rows]

    async def delete_file_rows(self, tenant_id: str, file_ids: list[str]) -> int:
        async with self.db.tenant(tenant_id) as conn:
            return _count(
                await conn.execute("DELETE FROM files WHERE id = ANY($1::text[])", list(file_ids))
            )

    async def triggers(
        self, tenant_id: str, principal_id: str | None = None, *, deleting: bool = False
    ) -> list[tuple[str, str]]:
        """The tenant's triggers (agent, name), or one owner's: their schedules go too."""
        async with self.db.tenant(tenant_id, deleting=deleting) as conn:
            rows = await conn.fetch(
                "SELECT agent_id, name FROM triggers WHERE $1::text IS NULL OR owner_id = $1",
                principal_id,
            )
        return [(r["agent_id"], r["name"]) for r in rows]

    async def delete_tenant_rows(self, tenant_id: str) -> dict[str, int]:
        async with self.db.tenant(tenant_id, deleting=True) as conn:
            tables = await tenant_tables(conn)
        return {
            table: await _delete_batches(
                lambda: self.db.tenant(tenant_id, deleting=True),
                table,
                "true",  # RLS limits it to the tenant
                (),
                self.batch_size,
            )
            for table in tables
        }

    async def remaining_rows(self, tenant_id: str) -> dict[str, int]:
        """Rows the tenant still has, by table (empty when nothing is left)."""
        async with self.db.tenant(tenant_id, deleting=True) as conn:
            left = {}
            for table in await tenant_tables(conn):
                count = await conn.fetchval(f'SELECT count(*) FROM "{table}"')  # noqa: S608
                if count:
                    left[table] = count
        return left

    async def finish_tenant(self, tenant_id: str) -> None:
        """Leave a tombstone: status `deleted`, name scrubbed. Refused if rows remain."""
        left = await self.remaining_rows(tenant_id)
        if left:
            raise RuntimeError(f"tenant {tenant_id} still has rows: {left}")
        async with self.db.tenant(tenant_id, deleting=True) as conn:
            await conn.execute("SELECT finish_tenant_deletion()")

    # --- users ---------------------------------------------------------------------------

    async def private_sources(self, tenant_id: str, principal_id: str) -> list[str]:
        """Sources this principal uploaded that only they can read: deleted with them."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                "SELECT id FROM knowledge_sources WHERE created_by = $1"
                " AND allowed_principals <@ ARRAY[$1]::text[]",
                principal_id,
            )
        return [str(r["id"]) for r in rows]

    async def delete_source_rows(self, tenant_id: str, source_id: str) -> None:
        """A source, its versions, chunks and vectors (its files are the worker's part)."""
        source_id = str(uuid.UUID(source_id))
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                "UPDATE knowledge_sources SET status = 'deleting' WHERE id = $1::uuid", source_id
            )  # retrieval stops serving it at once
        for table in ("knowledge_embeddings", "knowledge_chunks", "knowledge_versions"):
            await _delete_batches(
                lambda: self.db.tenant(tenant_id),
                table,
                "source_id = $1::uuid",
                (source_id,),
                self.batch_size,
            )
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute("DELETE FROM knowledge_sources WHERE id = $1::uuid", source_id)

    async def forget_principal_rows(self, tenant_id: str, principal_id: str) -> dict[str, int]:
        """Everything about a user that isn't a private document (those go first)."""
        if not principal_id or principal_id == EVERYONE:
            raise ValueError("a principal ID is required")
        out: dict[str, int] = {}
        async with self.db.tenant(tenant_id) as conn:
            out["memories"] = _count(
                await conn.execute("DELETE FROM memories WHERE principal_id = $1", principal_id)
            )
            out["access_lists"] = _count(
                await conn.execute(
                    "UPDATE knowledge_sources SET allowed_principals ="
                    " array_remove(allowed_principals, $1), updated_at = now()"
                    " WHERE $1 = ANY(allowed_principals)",
                    principal_id,
                )
            )
            # Their builder sessions (#162): the index goes; the conversation itself is
            # in the session's workflow history, which ages out with Temporal's retention.
            out["builder_sessions"] = _count(
                await conn.execute(
                    "DELETE FROM builder_sessions WHERE principal_id = $1", principal_id
                )
            )
            # Triggers they own (ADR 0018): their runs ran as them. Schedules go first.
            await conn.execute(
                """DELETE FROM trigger_firings f USING triggers t
                   WHERE f.tenant_id = t.tenant_id AND f.agent_id = t.agent_id
                     AND f.name = t.name AND t.owner_id = $1""",
                principal_id,
            )
            out["triggers"] = _count(
                await conn.execute("DELETE FROM triggers WHERE owner_id = $1", principal_id)
            )
            # Write records stay (they're the tenant's audit of external effects),
            # but no longer say who they were for.
            out["operations"] = _count(
                await conn.execute(
                    "UPDATE connector_operations SET principal_id = NULL WHERE principal_id = $1",
                    principal_id,
                )
            )
            out["principals"] = _count(
                await conn.execute(
                    "DELETE FROM principals WHERE external_id = $1 OR id::text = $1", principal_id
                )
            )
        return out

    # --- retention -------------------------------------------------------------------------

    async def expired_versions(
        self, tenant_id: str, policy: RetentionPolicy
    ) -> list[tuple[str, int]]:
        """Versions no longer served whose retention has passed: (source ID, version)."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """
                SELECT v.source_id, v.version FROM knowledge_versions v
                JOIN knowledge_sources s ON s.tenant_id = v.tenant_id AND s.id = v.source_id
                WHERE v.version IS DISTINCT FROM s.active_version AND (
                      (v.status = 'ready' AND v.updated_at < now() - $1::interval)
                   OR (v.status = 'failed' AND NOT v.quarantined
                       AND v.updated_at < now() - $2::interval)
                   OR (v.status = 'failed' AND v.quarantined
                       AND v.updated_at < now() - $3::interval))
                ORDER BY v.source_id, v.version
                """,
                timedelta(days=policy.superseded_versions),
                timedelta(days=policy.failed_versions),
                timedelta(days=policy.quarantined_versions),
            )
        return [(str(r["source_id"]), r["version"]) for r in rows]

    async def delete_version_rows(self, tenant_id: str, source_id: str, version: int) -> None:
        for table in ("knowledge_embeddings", "knowledge_chunks", "knowledge_versions"):
            await _delete_batches(
                lambda: self.db.tenant(tenant_id),
                table,
                "source_id = $1::uuid AND version = $2",
                (source_id, version),
                self.batch_size,
            )

    async def expire_operations(self, tenant_id: str, policy: RetentionPolicy) -> int:
        """Settled connector writes past retention. Unsettled ones are never expired."""
        return await _delete_batches(
            lambda: self.db.tenant(tenant_id),
            "connector_operations",
            "status IN ('confirmed', 'failed') AND updated_at < now() - $1::interval",
            (timedelta(days=policy.settled_operations),),
            self.batch_size,
        )

    async def tenants(self) -> list[str]:
        async with self.db.pool.acquire() as conn:
            ids = await conn.fetchval("SELECT array(SELECT list_tenant_ids())")
        return [str(t) for t in ids]


def _count(status: str) -> int:
    return int(status.split()[-1])
