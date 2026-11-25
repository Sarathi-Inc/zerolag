"""Files from the API (ADR 0019, #244).

- **Upload** (`POST /v1/files`): the file is the body. It's checked by its bytes (the
  type it says it is, and a type the platform takes), stored encrypted, and scanned by
  ClamAV on the ingestion workers. Until it's `clean`, no run can use it.
- **Who sees a file:** an upload, whoever uploaded it, and owners and admins; a run's
  file, whoever may read its run. Anyone else: as if it weren't there.
- **Downloads** come through here, as attachments (never shown inline), and only for a
  clean file. Each is an audit event.
"""

from __future__ import annotations

import logging
from typing import Any

from .identity import Identity
from .registry import require

log = logging.getLogger(__name__)

ADMIN_ROLES = ("owner", "admin")


class FileNotFound(Exception):
    pass


class FileNotReady(Exception):
    """It's still being scanned, or the scan refused it."""


class Files:
    def __init__(
        self,
        index: Any,  # platform_db.files.FileIndex
        vault: Any,  # agent_worker.files.FileVault
        client: Any,  # Temporal: starts each upload's scan
        runs: Any = None,  # runs.Runs: whether a caller may read a run's files
        *,
        max_bytes: int | None = None,
    ) -> None:
        from agent_worker.files import MAX_BYTES

        self.index, self.vault, self.client, self.runs = index, vault, client, runs
        self.max_bytes = max_bytes or MAX_BYTES

    async def upload(
        self, identity: Identity, data: bytes, *, filename: str | None, media_type: str | None
    ) -> dict[str, Any]:
        from agent_worker.files import check_content
        from agent_worker.files_scan import SCAN_WORKFLOW, ScanRequest, scan_id
        from agent_worker.knowledge.activities import TASK_QUEUE
        from platform_db.files import new_id

        require(identity, "run")
        kind = check_content(data, media_type or "", max_bytes=self.max_bytes)
        name = _name(filename)
        file_id = new_id()
        digest = await self.vault.put(identity.tenant_id, file_id, data)
        row = await self.index.add(
            identity.tenant_id, file_id, name=name, media_type=kind, size=len(data),
            sha256=digest, origin="upload", owner_id=identity.principal_id,
        )  # fmt: skip
        await self.client.start_workflow(
            SCAN_WORKFLOW,
            ScanRequest(identity.tenant_id, file_id),
            id=scan_id(identity.tenant_id, file_id),
            task_queue=TASK_QUEUE,
        )
        log.info("file %s uploaded by %s (%s, %d bytes)", file_id, identity.principal_id,
                 kind, len(data))  # fmt: skip
        return row.public()

    async def visible(self, identity: Identity, file_id: str) -> Any:
        """The file's row, if this caller may see it; otherwise it doesn't exist."""
        require(identity, "run")
        row = await self.index.get(identity.tenant_id, file_id)
        if row is None:
            raise FileNotFound(file_id)
        if row.origin == "upload":
            if row.owner_id != identity.principal_id and not identity.roles & set(ADMIN_ROLES):
                raise FileNotFound(file_id)
            return row
        if self.runs is None:
            raise FileNotFound(file_id)
        from agent_engine.errors import ExecutionNotFound

        try:
            await self.runs._visible(identity, row.run_id)  # a run's file: as its run is
        except ExecutionNotFound:
            raise FileNotFound(file_id) from None
        return row

    async def get(self, identity: Identity, file_id: str) -> dict[str, Any]:
        return (await self.visible(identity, file_id)).public()

    async def content(self, identity: Identity, file_id: str) -> tuple[Any, bytes]:
        row = await self.visible(identity, file_id)
        if row.state != "clean":
            raise FileNotReady(
                f"{file_id} is {row.state}" + (f": {row.reason}" if row.reason else "")
            )
        data = await self.vault.get(identity.tenant_id, file_id)
        log.info("file %s downloaded by %s", file_id, identity.principal_id)
        return row, data

    async def list(self, identity: Identity) -> list[dict[str, Any]]:
        require(identity, "run")
        admin = bool(identity.roles & set(ADMIN_ROLES))
        rows = await self.index.uploads(
            identity.tenant_id, None if admin else identity.principal_id
        )
        return [r.public() for r in rows]

    async def delete(self, identity: Identity, file_id: str) -> None:
        """An upload's owner deletes it (or an owner or admin). A run's files go with
        the run."""
        row = await self.visible(identity, file_id)
        if row.origin != "upload":
            raise FileNotFound(file_id)
        await self.vault.delete(identity.tenant_id, file_id)
        await self.index.delete(identity.tenant_id, file_id)


def _name(filename: str | None) -> str:
    """A name to show and to save as: no paths, no control characters."""
    import re

    base = (filename or "file").replace("\\", "/").rsplit("/", 1)[-1]
    clean = re.sub(r"[\x00-\x1f\x7f\"]+", "", base).strip()[:255]
    return clean or "file"


class FilesRefused(Exception):
    """A run's input names a file it can't use: not the caller's, not clean, not a type
    or size its contract takes."""


def file_properties(schema: dict[str, Any]) -> list[tuple[str, bool, dict[str, Any]]]:
    """The contract's file properties (`format: file`): name, whether it's a list of
    files, and the file's schema."""
    found = []
    for name, prop in (schema.get("properties") or {}).items():
        if not isinstance(prop, dict):
            continue
        if prop.get("format") == "file":
            found.append((name, False, prop))
        elif prop.get("type") == "array" and (prop.get("items") or {}).get("format") == "file":
            found.append((name, True, prop["items"]))
    return found


def allowed_types(prop: dict[str, Any]) -> set[str] | None:
    listed = prop.get("x-media-types")
    if listed:
        return set(listed)
    one = prop.get("contentMediaType")
    return {one} if one else None


async def admit_files(
    index: Any, identity: Identity, schema: dict[str, Any], value: dict[str, Any]
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The run's input with each file as its canonical reference, and the run's file
    scope (ADR 0019 §4). A file is named by its reference, or its bare ID."""
    props = file_properties(schema)
    if not props:
        return value, ()
    if index is None:
        raise FilesRefused("files aren't set up on this gateway")
    value, scope = dict(value), []
    for name, many, prop in props:
        if name not in value:
            continue
        given = value[name]
        if many and not isinstance(given, list):
            raise FilesRefused(f"'{name}' is a list of files")
        refs = []
        for item in given if many else [given]:
            ident = item.get("file_id") if isinstance(item, dict) else item
            if not isinstance(ident, str):
                raise FilesRefused(f"'{name}': a file is {{file_id: ...}} or its ID")
            row = await index.get(identity.tenant_id, ident)
            if row is None or row.origin != "upload" or row.owner_id != identity.principal_id:
                raise FilesRefused(f"'{name}': no file {ident} of yours")
            if row.state != "clean":
                raise FilesRefused(f"'{name}': {ident} is {row.state}"
                                   + (f" ({row.reason})" if row.reason else ""))  # fmt: skip
            types = allowed_types(prop)
            if types is not None and row.media_type not in types:
                raise FilesRefused(f"'{name}' takes {', '.join(sorted(types))}, "
                                   f"not {row.media_type}")  # fmt: skip
            limit = prop.get("x-max-bytes")
            if isinstance(limit, int) and row.size > limit:
                raise FilesRefused(f"'{name}' takes files of at most {limit} bytes")
            refs.append(row.ref())
            scope.append(row.id)
        value[name] = refs if many else refs[0]
    return value, tuple(dict.fromkeys(scope))
