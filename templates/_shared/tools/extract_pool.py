"""Vendored from Zerolag's services/zerolag/zerolag/tools/extract_pool.py: keep identical (templates/test_vendored_tools.py checks).

A pool of exactly two killable worker processes for page extraction.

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
import os
import struct
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

POOL_SIZE = 2
EXTRACT_TIMEOUT_S = 8.0
MAX_REPLY_BYTES = 16 * 1024 * 1024
REAP_TIMEOUT_S = 2.0  # each of: draining a killed worker's output, waiting for its exit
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
            if slot.proc is not None:  # died on its own while idle
                _close_transport(slot.proc)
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
        except Exception:  # noqa: BLE001 — timeout, death, a bad or huge reply: fall back
            return None
        finally:
            if clean:
                self._free.put_nowait(slot)
            else:
                self._kill_then_release(slot)

    def _kill_then_release(self, slot: _Slot) -> None:
        proc, slot.proc = slot.proc, None
        if proc is None:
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
            await _terminate(proc)
        finally:
            self._free.put_nowait(slot)

    async def shutdown(self) -> None:
        procs = []
        for slot in self._slots:
            proc, slot.proc = slot.proc, None
            if proc is not None:
                procs.append(proc)
        await asyncio.gather(*(_terminate(p) for p in procs), return_exceptions=True)
        if self._reapers:
            _, pending = await asyncio.wait(set(self._reapers), timeout=REAP_TIMEOUT_S * 2.5)
            for task in pending:  # _terminate is bounded, so this is belt and braces
                task.cancel()

    def kill_now(self) -> None:
        """Synchronous best-effort kill and reap (when the pool's event loop is gone)."""
        for slot in self._slots:
            proc, slot.proc = slot.proc, None
            if proc is None:
                continue
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline:
                try:
                    pid, _ = os.waitpid(proc.pid, os.WNOHANG)
                except ChildProcessError:  # already reaped (by asyncio's child watcher)
                    break
                if pid:
                    break
                time.sleep(0.01)
            _close_transport(proc)


def _close_transport(proc: asyncio.subprocess.Process) -> None:
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        with contextlib.suppress(Exception):
            transport.close()


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """Kill proc and wait for it, bounded. Process.wait() only returns once every pipe
    has disconnected, and a stdout transport paused on a large buffered reply never
    does — so drain the output first, and force-close the transport if anything stalls."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    try:
        if proc.stdout is not None:
            await asyncio.wait_for(proc.stdout.read(), REAP_TIMEOUT_S)  # discard; to EOF
        await asyncio.wait_for(proc.wait(), REAP_TIMEOUT_S)
    except Exception:  # noqa: BLE001 — timeouts or a broken pipe: close it ourselves
        log.warning("extraction worker %s did not exit cleanly; closing it", proc.pid)
    finally:
        _close_transport(proc)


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
