"""Files in and out of connector steps (ADR 0019 §4-6, #244).

- **In:** a file reference in a step's input (`{file_id: ...}`) becomes the piece's own
  file value, its bytes in the call: a sandbox never reads storage. Only a file in the
  run's scope (its input named it) or one this run's own steps made; only a clean one.
  At most `max_call_bytes` of files a call.
- **Out:** a file a piece writes becomes a run file: encrypted, scanned before any step
  may use it (it came from outside), and the step's output gets its reference. Never a
  raw storage key.
"""

from __future__ import annotations

import base64
import hashlib
import re
from typing import Any

from agent_engine import NodeError
from agent_spec import CanonicalError

FILE_ID = re.compile(r"^fil_[0-9a-f]{32}$")
MARK = "__agent_builder_file"  # the piece runtime turns these into ApFile values
MAX_CALL_BYTES = 20 * 1024 * 1024


def is_ref(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("file_id"), str) and bool(
        FILE_ID.match(value["file_id"]))  # fmt: skip


class RunFiles:
    def __init__(
        self,
        index: Any,  # platform_db.files.FileIndex
        vault: Any,  # files.FileVault
        scanner: Any = None,  # knowledge.scanner.Scanner; None: a file written stays unscanned
        *,
        max_call_bytes: int = MAX_CALL_BYTES,
    ) -> None:
        self.index, self.vault, self.scanner = index, vault, scanner
        self.max_call_bytes = max_call_bytes

    async def inline(
        self, call: Any, props: dict[str, Any], *, max_bytes: int | None = None
    ) -> dict[str, Any]:
        """The step's input with each file reference as the piece's file value. At most
        `max_call_bytes` of files, or the action's own `max_bytes` if less."""
        refs: list[str] = []
        _collect(props, refs)
        if not refs:
            return props
        if not call.tenant_id:
            raise NodeError(CanonicalError.NOT_AUTHORIZED, "a file needs its run's tenant")
        rows = await self.index.many(call.tenant_id, sorted(set(refs)))
        limit = min(self.max_call_bytes, max_bytes or self.max_call_bytes)
        total, loaded = 0, {}
        for ident in dict.fromkeys(refs):
            row = self._usable(call, ident, rows.get(ident))
            total += row.size
            if total > limit:
                too_big = f"a step takes at most {limit} bytes of files"
                raise NodeError(CanonicalError.INVALID_INPUT, too_big)
            data = await self.vault.get(call.tenant_id, ident)
            name = row.name
            loaded[ident] = {MARK: True, "filename": name,
                             "extension": name.rsplit(".", 1)[-1] if "." in name else "",
                             "base64": base64.b64encode(data).decode()}  # fmt: skip
        return _swap(props, loaded)

    async def load(self, call: Any, ref: Any, *, max_bytes: int) -> tuple[Any, bytes]:
        """One file a step names, if it's this run's and clean: its row and bytes."""
        if not is_ref(ref):
            raise NodeError(CanonicalError.INVALID_INPUT, "a file is {file_id: ...}")
        if not call.tenant_id:
            raise NodeError(CanonicalError.NOT_AUTHORIZED, "a file needs its run's tenant")
        ident = ref["file_id"]
        rows = await self.index.many(call.tenant_id, [ident])
        row = self._usable(call, ident, rows.get(ident))
        if row.size > max_bytes:
            raise NodeError(CanonicalError.INVALID_INPUT,
                            f"{row.name} is over {max_bytes} bytes")  # fmt: skip
        return row, await self.vault.get(call.tenant_id, ident)

    async def add_rendered(self, call: Any, name: str, data: bytes) -> Any:
        """A PDF the platform rendered from the run's own data (#246): a run file, clean
        without a scan. Its ID comes from the step's idempotency key, so a retried step
        finds the file it made, never makes a second."""
        if not call.tenant_id:
            raise NodeError(CanonicalError.NOT_AUTHORIZED, "a file needs its run's tenant")
        key = f"render:{call.tenant_id}:{call.idempotency_key}".encode()
        file_id = "fil_" + hashlib.sha256(key).hexdigest()[:32]
        found = (await self.index.many(call.tenant_id, [file_id])).get(file_id)
        if found is not None:
            return found
        digest = await self.vault.put(call.tenant_id, file_id, data)
        try:
            return await self.index.add(
                call.tenant_id, file_id, name=name, media_type="application/pdf",
                size=len(data), sha256=digest, origin="render", run_id=call.execution_id,
                state="clean",
            )  # fmt: skip
        except Exception as exc:  # another attempt added it first
            if type(exc).__name__ != "UniqueViolationError":
                raise
            return (await self.index.many(call.tenant_id, [file_id]))[file_id]

    @staticmethod
    def _usable(call: Any, ident: str, row: Any) -> Any:
        """The run may use it (ADR 0019 §4): in its scope or made by its own steps; and
        only once it's clean."""
        scope = set(call.files or ())
        if row is None or not (ident in scope or row.run_id == call.execution_id):
            raise NodeError(CanonicalError.NOT_AUTHORIZED, f"{ident} isn't one of this run's files")
        if row.state != "clean":
            raise NodeError(CanonicalError.INVALID_INPUT, f"{ident} is {row.state}"
                            + (f": {row.reason}" if row.reason else ""))  # fmt: skip
        return row

    async def keep(self, call: Any, written: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Each file the piece wrote, as a run file: its reference, with its state."""
        from platform_db.files import new_id

        from .files import MEDIA_TYPES

        out = []
        for f in written:
            data = base64.b64decode(f["data"])
            name = re.sub(r"[\x00-\x1f\x7f\"/\\]+", "_", str(f.get("name") or "file"))[:255]
            media_type = _media_type(name, data)
            file_id = new_id()
            digest = await self.vault.put(call.tenant_id, file_id, data)
            row = await self.index.add(
                call.tenant_id, file_id, name=name or "file", media_type=media_type,
                size=len(data), sha256=digest or hashlib.sha256(data).hexdigest(),
                origin="connector", run_id=call.execution_id,
            )  # fmt: skip
            state, reason = "scanning", None
            if media_type not in MEDIA_TYPES:
                state, reason = "refused", f"{media_type} isn't a type the platform takes"
            elif self.scanner is not None:
                result = await self.scanner.scan(data)
                state = "clean" if result.clean else "refused"
                if not result.clean:
                    reason = f"the virus scanner found {result.signature or 'something'}"
            if state != "scanning":
                await self.index.scanned(call.tenant_id, file_id, state == "clean", reason)
            if state == "refused":
                await self.vault.delete(call.tenant_id, file_id)
            out.append(row.ref() | {"state": state} | ({"reason": reason} if reason else {}))
        return out


def _collect(value: Any, refs: list[str]) -> None:
    if is_ref(value):
        refs.append(value["file_id"])
    elif isinstance(value, dict):
        for v in value.values():
            _collect(v, refs)
    elif isinstance(value, list):
        for v in value:
            _collect(v, refs)


def _swap(value: Any, loaded: dict[str, Any]) -> Any:
    if is_ref(value):
        return loaded[value["file_id"]]
    if isinstance(value, dict):
        return {k: _swap(v, loaded) for k, v in value.items()}
    if isinstance(value, list):
        return [_swap(v, loaded) for v in value]
    return value


def _media_type(name: str, data: bytes) -> str:
    """What a written file is, by its bytes first, then its name."""
    import mimetypes

    from .files import FileRefused, check_content

    guessed = mimetypes.guess_type(name)[0] or "application/octet-stream"
    for candidate in (guessed, "application/pdf", "image/png", "image/jpeg", "text/plain"):
        try:
            return check_content(data, candidate, max_bytes=len(data) + 1)
        except FileRefused:
            continue
    return guessed
