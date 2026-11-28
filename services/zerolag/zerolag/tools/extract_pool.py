"""A pool of exactly two killable worker processes for page extraction.

trafilatura/lxml can take minutes or gigabytes on hostile HTML, and a thread can't be
stopped. So extraction runs in long-lived worker processes (`extract_worker.py`), at
most two jobs at a time. A job that overruns EXTRACT_TIMEOUT_S, or whose worker dies,
gets its worker killed (respawned lazily on next use) and the caller falls back to the
linear tag stripper. A slot is handed to the next caller only once its worker has
returned or has been killed *and reaped* — also when the waiting call is cancelled.
"""

import asyncio
import contextlib
import json
import logging
import struct
import sys
from pathlib import Path

log = logging.getLogger(__name__)

POOL_SIZE = 2
EXTRACT_TIMEOUT_S = 8.0
MAX_REPLY_BYTES = 16 * 1024 * 1024
WORKER = Path(__file__).with_name("extract_worker.py")


class _WorkerDied(Exception):
    pass


class _Slot:
    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None


async def _read_frame(proc: asyncio.subprocess.Process):
    try:
        head = await proc.stdout.readexactly(4)
        (n,) = struct.unpack(">I", head)
        if n > MAX_REPLY_BYTES:
            raise _WorkerDied
        return json.loads(await proc.stdout.readexactly(n))
    except (asyncio.IncompleteReadError, ValueError) as e:
        raise _WorkerDied from e


class ExtractPool:
    def __init__(self, size: int = POOL_SIZE) -> None:
        # LIFO: the most recently used (warm) worker is reused first.
        self._free: asyncio.LifoQueue[_Slot] = asyncio.LifoQueue()
        self._slots = [_Slot() for _ in range(size)]
        for slot in self._slots:
            self._free.put_nowait(slot)
        self._reapers: set[asyncio.Task] = set()
        self.spawned = 0  # workers started so far (for tests and logs)

    def free_slots(self) -> int:
        return self._free.qsize()

    def live_workers(self) -> list[asyncio.subprocess.Process]:
        return [s.proc for s in self._slots if s.proc is not None and s.proc.returncode is None]

    async def _spawn(self, slot: _Slot) -> None:
        slot.proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(WORKER),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={},  # no provider keys or proxies in the worker
        )
        self.spawned += 1
        if (await _read_frame(slot.proc)) != {"ready": True}:
            raise _WorkerDied

    async def _run(self, slot: _Slot, html: str, url: str):
        if slot.proc is None or slot.proc.returncode is not None:
            await self._spawn(slot)
        data = json.dumps({"html": html, "url": url}).encode("utf-8")
        try:
            slot.proc.stdin.write(struct.pack(">I", len(data)) + data)
            await slot.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as e:
            raise _WorkerDied from e
        reply = await _read_frame(slot.proc)
        if reply is None:
            return None
        return str(reply["title"]), str(reply["text"])

    async def extract(self, html: str, url: str) -> tuple[str, str] | None:
        """(title, text) from trafilatura, or None (nothing found, timeout, or crash)."""
        slot = await self._free.get()
        clean = False
        try:
            result = await asyncio.wait_for(self._run(slot, html, url), EXTRACT_TIMEOUT_S)
            clean = True
            return result
        except (TimeoutError, _WorkerDied, OSError, KeyError, TypeError):
            return None
        finally:
            if clean:
                self._free.put_nowait(slot)
            else:
                self._kill_then_release(slot)

    def _kill_then_release(self, slot: _Slot) -> None:
        proc, slot.proc = slot.proc, None
        if proc is None or proc.returncode is not None:
            self._free.put_nowait(slot)
            return
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        # Reap in a task of its own so it completes even when the caller was cancelled.
        task = asyncio.get_running_loop().create_task(self._reap(proc, slot))
        self._reapers.add(task)
        task.add_done_callback(self._reapers.discard)

    async def _reap(self, proc: asyncio.subprocess.Process, slot: _Slot) -> None:
        try:
            await proc.wait()
        finally:
            self._free.put_nowait(slot)

    async def shutdown(self) -> None:
        for slot in self._slots:
            proc, slot.proc = slot.proc, None
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
        if self._reapers:
            await asyncio.gather(*self._reapers, return_exceptions=True)

    def kill_now(self) -> None:
        """Synchronous best-effort kill (when the pool's event loop is gone)."""
        for slot in self._slots:
            if slot.proc is not None and slot.proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    slot.proc.kill()
            slot.proc = None


_POOL: ExtractPool | None = None
_POOL_LOOP: asyncio.AbstractEventLoop | None = None


def get_pool() -> ExtractPool:
    """The pool for the running event loop, created lazily (workers start on first use)."""
    global _POOL, _POOL_LOOP
    loop = asyncio.get_running_loop()
    if _POOL is None or _POOL_LOOP is not loop:
        if _POOL is not None:
            _POOL.kill_now()
        _POOL, _POOL_LOOP = ExtractPool(), loop
    return _POOL


async def shutdown() -> None:
    """Stop the workers (app shutdown)."""
    global _POOL, _POOL_LOOP
    pool, _POOL, _POOL_LOOP = _POOL, None, None
    if pool is not None:
        try:
            await pool.shutdown()
        except Exception:
            log.exception("could not stop the page-extraction workers")
