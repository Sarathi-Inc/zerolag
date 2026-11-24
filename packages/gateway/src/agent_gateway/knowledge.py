"""Knowledge sources from the API (ADR 0008, #219).

Owners and admins create sources, upload documents into them, choose who may read
them, and delete them. Everyone sees the sources they may read, and how each
document's ingestion went.

- **Upload:** the gateway stores the file and starts its ingestion (`Ingestion`): a
  durable workflow on the workers scans it with ClamAV, parses it with Tika, chunks it
  and embeds it. A new version replaces the old one once it's ready. The same bytes
  again are the same version.
- **Who reads:** a source's access list is principals, or everyone in the tenant.
  Retrieval checks it on every search, for the person a run acts for (ADR 0008 §5).
- **Delete:** the source stops being served at once (`deleting`), then a workflow
  removes its files and rows.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from .identity import Identity
from .registry import require

ADMIN_ROLES = ("owner", "admin")
KEY = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
MEDIA_TYPES = {
    "application/pdf",
    "text/plain",
    "text/markdown",
    "text/html",
    "text/csv",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.oasis.opendocument.text",
    "application/rtf",
}


class KnowledgeRefused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def _source(s: Any, versions: list[Any] | None = None) -> dict[str, Any]:
    from platform_db.knowledge import EVERYONE

    out = {
        "id": s.id,
        "name": s.name,
        "key": s.key,
        "everyone": EVERYONE in s.allowed_principals,
        "readers": [p for p in s.allowed_principals if p != EVERYONE],
        "created_by": s.created_by,
        "active_version": s.active_version,
        "status": s.status,
        "created_at": s.created_at.isoformat(),
        "updated_at": s.updated_at.isoformat(),
    }
    if versions is not None:
        out["versions"] = [_version(v) for v in versions]
    return out


def _version(v: Any) -> dict[str, Any]:
    return {
        "version": v.version,
        "filename": v.filename,
        "media_type": v.media_type,
        "size_bytes": v.size_bytes,
        "sha256": v.sha256,
        "status": v.status,  # queued … ready, or failed
        "error": v.error,  # why it failed: e.g. a scan found malware, or it couldn't be parsed
        "quarantined": v.quarantined,
        "chunks": v.chunk_count,
        "created_at": v.created_at.isoformat(),
        "ready_at": v.ready_at.isoformat() if v.ready_at else None,
    }


class Knowledge:
    def __init__(
        self,
        db: Any,
        *,
        ingestion: Any = None,  # agent_worker.knowledge.activities.Ingestion
        delete: Callable[[str, str], Awaitable[Any]] | None = None,  # starts the workflow
        max_bytes: int = 50 * 1024 * 1024,
    ) -> None:
        from platform_db.knowledge import KnowledgeStore

        self.store = KnowledgeStore(db)
        self.ingestion, self.delete_workflow, self.max_bytes = ingestion, delete, max_bytes

    # --- reading ------------------------------------------------------------------------------

    async def list(self, me: Identity) -> list[dict[str, Any]]:
        require(me, "read_agents")
        readable_by = None if _admin(me) else me.principal_id
        found = await self.store.list_sources(me.tenant_id, readable_by=readable_by)
        return [_source(s) for s in found]

    async def get(self, me: Identity, source_id: str) -> dict[str, Any]:
        source = await self._visible(me, source_id)
        return _source(source, await self.store.versions(me.tenant_id, source.id))

    # --- managing (owners and admins) ---------------------------------------------------------

    async def create(
        self,
        me: Identity,
        *,
        name: str,
        key: str | None,
        everyone: bool,
        readers: list[str],
    ) -> dict[str, Any]:
        from platform_db.knowledge import EVERYONE

        self._manager(me)
        if key is not None and not KEY.match(key):
            raise KnowledgeRefused(422, "invalid_input", "a key is lowercase letters, digits, "
                                   "- and _, starting with a letter")  # fmt: skip
        allowed = _allowed(everyone, readers, EVERYONE)
        try:
            made = await self.store.create_source(
                me.tenant_id, name=name, created_by=me.principal_id,
                allowed_principals=allowed, key=key,
            )  # fmt: skip
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise KnowledgeRefused(409, "invalid_input", f"the key '{key}' is taken") from None
            raise
        return _source(made, [])

    async def set_access(
        self, me: Identity, source_id: str, *, everyone: bool, readers: list[str]
    ) -> dict[str, Any]:
        from platform_db.knowledge import EVERYONE

        self._manager(me)
        source = await self._visible(me, source_id)
        done = await self.store.set_access(
            me.tenant_id, source.id, _allowed(everyone, readers, EVERYONE)
        )
        return _source(done)

    async def upload(
        self,
        me: Identity,
        source_id: str,
        data: bytes,
        *,
        filename: str | None,
        media_type: str | None,
    ) -> dict[str, Any]:
        self._manager(me)
        if self.ingestion is None:
            raise KnowledgeRefused(503, "unavailable", "document ingestion isn't set up here")
        source = await self._visible(me, source_id)
        media = (media_type or "").split(";")[0].strip().lower() or None
        if media not in MEDIA_TYPES:
            raise KnowledgeRefused(
                415, "invalid_input", f"documents are one of: {', '.join(sorted(MEDIA_TYPES))}"
            )
        if not data:
            raise KnowledgeRefused(422, "invalid_input", "the document is empty")
        if len(data) > self.max_bytes:
            raise KnowledgeRefused(413, "invalid_input",
                                   f"documents are at most {self.max_bytes} bytes")  # fmt: skip
        version = await self.ingestion.upload(
            me.tenant_id, source.id, data, filename=_filename(filename), media_type=media
        )
        return {"source_id": source.id, **_version(version)}

    async def delete(self, me: Identity, source_id: str) -> dict[str, Any]:
        self._manager(me)
        if self.delete_workflow is None:
            raise KnowledgeRefused(503, "unavailable", "deleting sources isn't set up here")
        source = await self._visible(me, source_id)
        gone = await self.store.mark_deleting(me.tenant_id, source.id)  # unserved from now
        await self.delete_workflow(me.tenant_id, source.id)
        return {"id": gone.id, "status": "deleting"}

    # --- internals ----------------------------------------------------------------------------

    @staticmethod
    def _manager(me: Identity) -> None:
        require(me, "knowledge")  # owners and admins

    async def _visible(self, me: Identity, source_id: str) -> Any:
        """The source, if it's live and the caller may see it; else 404, as for a missing
        one (whether it exists isn't anyone else's business)."""
        from platform_db.knowledge import EVERYONE, SourceNotFound

        require(me, "read_agents")
        try:
            source = await self.store.get_source(me.tenant_id, source_id)
        except SourceNotFound:
            source = None
        readable = source is not None and (
            _admin(me) or bool({me.principal_id, EVERYONE} & set(source.allowed_principals))
        )
        if source is None or not readable or source.status != "active":
            raise KnowledgeRefused(404, "not_found", "no such knowledge source")
        return source


def _admin(me: Identity) -> bool:
    return bool(me.roles & set(ADMIN_ROLES))


def _allowed(everyone: bool, readers: list[str], everyone_token: str) -> list[str]:
    readers = [r.strip() for r in readers if r.strip()]
    if everyone_token in readers:
        raise KnowledgeRefused(422, "invalid_input", "use everyone: true, not '*'")
    if not everyone and not readers:
        raise KnowledgeRefused(422, "invalid_input", "say who may read it: everyone, or readers")
    return [everyone_token] if everyone else readers


def _filename(name: str | None) -> str | None:
    if not name:
        return None
    base = name.replace("\\", "/").rsplit("/", 1)[-1]  # never a path
    base = "".join(c for c in base if c.isprintable())[:255].strip()
    return base or None
