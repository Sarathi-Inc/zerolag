"""Files in runs (ADR 0019, #244): their rows. Their bytes are encrypted in object
storage (`agent_worker.files`); runs carry only references."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

UPLOAD_DAYS = 7  # an upload no run uses
RUN_FILE_DAYS = 35  # a run's files: as long as its payloads (the retention job's)


@dataclass(frozen=True)
class FileRow:
    id: str
    name: str
    media_type: str
    size: int
    sha256: str
    origin: str
    owner_id: str | None
    run_id: str | None
    state: str
    reason: str | None
    expires_at: datetime | None
    created_at: datetime

    def ref(self) -> dict[str, Any]:
        """What a run carries: never the bytes."""
        return {"file_id": self.id, "name": self.name, "media_type": self.media_type,
                "size": self.size}  # fmt: skip

    def public(self) -> dict[str, Any]:
        return self.ref() | {
            "state": self.state,
            "reason": self.reason,
            "origin": self.origin,
            "owner": self.owner_id,
            "run_id": self.run_id,
            "sha256": self.sha256,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "created_at": self.created_at.isoformat(),
        }


def new_id() -> str:
    return f"fil_{secrets.token_hex(16)}"


def _row(r: Any) -> FileRow:
    return FileRow(
        id=r["id"], name=r["name"], media_type=r["media_type"], size=r["size"],
        sha256=r["sha256"], origin=r["origin"], owner_id=r["owner_id"], run_id=r["run_id"],
        state=r["state"], reason=r["reason"], expires_at=r["expires_at"],
        created_at=r["created_at"],
    )  # fmt: skip


class FileIndex:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def add(
        self,
        tenant_id: str,
        file_id: str,
        *,
        name: str,
        media_type: str,
        size: int,
        sha256: str,
        origin: str,
        owner_id: str | None = None,
        run_id: str | None = None,
        state: str = "scanning",
    ) -> FileRow:
        days = UPLOAD_DAYS if origin == "upload" else RUN_FILE_DAYS
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """INSERT INTO files (tenant_id, id, name, media_type, size, sha256, origin,
                       owner_id, run_id, state, expires_at)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                   RETURNING *""",
                file_id, name, media_type, size, sha256, origin, owner_id, run_id, state,
                datetime.now(UTC) + timedelta(days=days),
            )  # fmt: skip
        return _row(row)

    async def get(self, tenant_id: str, file_id: str) -> FileRow | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                "SELECT * FROM files WHERE tenant_id = app_tenant() AND id = $1", file_id
            )
        return _row(row) if row else None

    async def many(self, tenant_id: str, ids: list[str]) -> dict[str, FileRow]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                "SELECT * FROM files WHERE tenant_id = app_tenant() AND id = ANY($1::text[])",
                list(ids),
            )
        return {r["id"]: _row(r) for r in rows}

    async def scanned(self, tenant_id: str, file_id: str, clean: bool, reason: str | None) -> None:
        """The scan's verdict. Only a file still scanning changes: a verdict stands."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE files SET state = $2, reason = $3
                   WHERE tenant_id = app_tenant() AND id = $1 AND state = 'scanning'""",
                file_id,
                "clean" if clean else "refused",
                reason,
            )

    async def keep_for_run(self, tenant_id: str, file_ids: list[str]) -> None:
        """Uploads a run uses last as long as its own files do."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE files SET expires_at = greatest(expires_at, $2)
                   WHERE tenant_id = app_tenant() AND id = ANY($1::text[])""",
                list(file_ids),
                datetime.now(UTC) + timedelta(days=RUN_FILE_DAYS),
            )

    async def uploads(
        self, tenant_id: str, owner_id: str | None, limit: int = 100
    ) -> list[FileRow]:
        """An owner's uploads, newest first (None: everyone's, for owners and admins)."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT * FROM files WHERE tenant_id = app_tenant() AND origin = 'upload'
                     AND ($1::text IS NULL OR owner_id = $1)
                   ORDER BY created_at DESC LIMIT $2""",
                owner_id,
                limit,
            )
        return [_row(r) for r in rows]

    async def of_run(self, tenant_id: str, run_id: str) -> list[FileRow]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                "SELECT * FROM files WHERE tenant_id = app_tenant() AND run_id = $1", run_id
            )
        return [_row(r) for r in rows]

    async def delete(self, tenant_id: str, file_id: str) -> bool:
        async with self.db.tenant(tenant_id) as conn:
            done = await conn.fetchval(
                "DELETE FROM files WHERE tenant_id = app_tenant() AND id = $1 RETURNING 1",
                file_id,
            )
        return bool(done)

    async def expired(self, tenant_id: str, limit: int = 500) -> list[str]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT id FROM files WHERE tenant_id = app_tenant() AND expires_at < now()
                   ORDER BY expires_at LIMIT $1""",
                limit,
            )
        return [r["id"] for r in rows]
