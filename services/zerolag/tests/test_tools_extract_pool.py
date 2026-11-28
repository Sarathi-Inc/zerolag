"""The killable extraction workers: real worker processes, small inputs, short deadlines."""

import asyncio
import contextlib

import pytest

from zerolag.tools import extract_pool
from zerolag.tools.extract_pool import ExtractPool

ARTICLE = (
    "<html><head><title>Lighthouse keepers</title></head><body><article>"
    + "<p>The keeper climbed the spiral stairs every evening to light the lamp.</p>" * 12
    + "</article></body></html>"
)
SLOW = "<html><body><table><tr>" + "<td>x" * 200_000  # trafilatura: tens of seconds


@pytest.fixture
async def pool():
    p = ExtractPool()
    try:
        yield p
    finally:
        await p.shutdown()


async def _settle(p: ExtractPool):
    for _ in range(200):
        if p.free_slots() == 2 and not p._reapers:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("slots never came back")


async def test_a_normal_page_is_extracted_by_trafilatura(pool):
    title, text = await pool.extract(ARTICLE, "https://example.com/")
    assert title == "Lighthouse keepers"
    assert "spiral stairs" in text
    assert pool.spawned == 1
    title2, _ = await pool.extract(ARTICLE, "https://example.com/")  # the worker is reused
    assert title2 == "Lighthouse keepers" and pool.spawned == 1


async def test_nothing_to_extract_is_none(pool):
    assert await pool.extract("<html></html>", "https://example.com/") is None


async def test_a_dead_worker_is_respawned(pool):
    await pool.extract(ARTICLE, "https://example.com/")
    (proc,) = pool.live_workers()
    proc.kill()
    await proc.wait()
    title, _ = await pool.extract(ARTICLE, "https://example.com/")
    assert title == "Lighthouse keepers"
    assert pool.spawned == 2


async def test_a_worker_dying_mid_job_means_fallback_and_respawn(pool):
    await pool.extract(ARTICLE, "https://example.com/")  # warm
    job = asyncio.create_task(pool.extract(SLOW, "https://example.com/"))
    await asyncio.sleep(0.3)
    (proc,) = pool.live_workers()
    proc.kill()
    assert await job is None
    await _settle(pool)
    title, _ = await pool.extract(ARTICLE, "https://example.com/")
    assert title == "Lighthouse keepers"


async def test_an_overrunning_job_is_killed_at_the_deadline(pool, monkeypatch):
    monkeypatch.setattr(extract_pool, "EXTRACT_TIMEOUT_S", 1.5)
    await pool.extract(ARTICLE, "https://example.com/")  # warm, so the deadline is the job's
    (proc,) = pool.live_workers()
    loop = asyncio.get_running_loop()
    start = loop.time()
    assert await pool.extract(SLOW, "https://example.com/") is None
    assert loop.time() - start < 3
    await _settle(pool)
    assert proc.returncode is not None  # killed, not left running
    assert pool.live_workers() == []


async def test_cancellation_releases_the_slot_only_after_the_worker_is_dead(pool):
    await pool.extract(ARTICLE, "https://example.com/")  # warm
    (proc,) = pool.live_workers()
    released_while_alive = []
    real_put = pool._free.put_nowait

    def put(slot):
        released_while_alive.append(proc.returncode is None)
        real_put(slot)

    pool._free.put_nowait = put
    job = asyncio.create_task(pool.extract(SLOW, "https://example.com/"))
    await asyncio.sleep(0.3)
    assert pool.free_slots() == 1
    job.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await job
    await _settle(pool)
    assert proc.returncode is not None
    assert released_while_alive == [False]


async def test_at_most_two_workers_and_two_jobs(pool, monkeypatch):
    monkeypatch.setattr(extract_pool, "EXTRACT_TIMEOUT_S", 1.0)
    peak = 0

    async def watch():
        nonlocal peak
        while True:
            peak = max(peak, len(pool.live_workers()))
            await asyncio.sleep(0.02)

    watcher = asyncio.create_task(watch())
    try:
        results = await asyncio.gather(
            *(pool.extract(SLOW, "https://x.example/") for _ in range(5))
        )
    finally:
        watcher.cancel()
    assert results == [None] * 5
    assert peak <= 2
    await _settle(pool)


async def test_shutdown_stops_the_workers(pool):
    await asyncio.gather(*(pool.extract(ARTICLE, "https://example.com/") for _ in range(2)))
    procs = pool.live_workers()
    assert 1 <= len(procs) <= 2
    await pool.shutdown()
    assert all(p.returncode is not None for p in procs)


async def test_the_module_pool_is_per_loop_and_shuts_down():
    p = extract_pool.get_pool()
    assert extract_pool.get_pool() is p
    await p.extract(ARTICLE, "https://example.com/")
    procs = p.live_workers()
    await extract_pool.shutdown()
    assert all(proc.returncode is not None for proc in procs)
    assert extract_pool.get_pool() is not p
    await extract_pool.shutdown()


# --- fix round 5: a killed worker with a big reply still in the pipe --------------------

FAKE_WORKER = r"""
import json, struct, sys, time
out = sys.stdout.buffer
def frame(obj):
    data = json.dumps(obj).encode() if not isinstance(obj, bytes) else obj
    out.write(struct.pack(">I", len(data)) + data)
    out.flush()
frame({"ready": True})
inp = sys.stdin.buffer
(n,) = struct.unpack(">I", inp.read(4))
inp.read(n)
mode = sys.argv[1]
if mode == "big":  # ~6 MB reply, written as fast as the pipe allows, then hang
    frame({"title": "t", "text": "一" * 1_000_000})
elif mode == "deep":  # valid JSON that json.loads can't parse without RecursionError
    frame(b"[" * 200_000 + b"]" * 200_000)
time.sleep(60)
"""


@pytest.fixture
def fake_worker(tmp_path, monkeypatch):
    def use(mode):
        script = tmp_path / f"fake_{mode}.py"
        script.write_text(FAKE_WORKER.replace("sys.argv[1]", repr(mode)))
        monkeypatch.setattr(extract_pool, "WORKER", script)

    return use


async def _warm(p: ExtractPool):
    slot = await p._free.get()
    await p._spawn(slot)
    p._free.put_nowait(slot)


async def test_timeout_mid_reply_gives_the_slot_back(fake_worker, monkeypatch):
    fake_worker("big")
    for i in range(12):
        p = ExtractPool(size=1)
        await _warm(p)  # so the deadline lands in the reply transfer, not the spawn
        monkeypatch.setattr(extract_pool, "EXTRACT_TIMEOUT_S", 0.002 + 0.002 * (i % 6))
        await p.extract("<p>x</p>", "https://example.com/")
        slot = await asyncio.wait_for(p._free.get(), 6)  # never leaked
        p._free.put_nowait(slot)
        await asyncio.wait_for(p.shutdown(), 6)
        assert p._reapers == set()


async def test_cancel_mid_reply_gives_the_slot_back_and_shutdown_completes(fake_worker):
    fake_worker("big")
    p = ExtractPool(size=1)
    await _warm(p)
    job = asyncio.create_task(p.extract("<p>x</p>", "https://example.com/"))
    await asyncio.sleep(0.01)
    job.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await job
    slot = await asyncio.wait_for(p._free.get(), 6)
    p._free.put_nowait(slot)
    await asyncio.wait_for(p.shutdown(), 6)


async def test_shutdown_is_bounded_with_a_stuck_worker(fake_worker):
    fake_worker("big")
    p = ExtractPool(size=1)
    await _warm(p)
    job = asyncio.create_task(p.extract("<p>x</p>", "https://example.com/"))
    await asyncio.sleep(0.05)  # the reply is now buffered and the worker sleeps
    await asyncio.wait_for(p.shutdown(), 8)
    job.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await job
    assert p.live_workers() == []


async def test_a_reply_that_breaks_the_json_decoder_is_a_worker_failure(fake_worker):
    fake_worker("deep")
    p = ExtractPool(size=1)
    await _warm(p)
    assert await p.extract("<p>x</p>", "https://example.com/") is None
    slot = await asyncio.wait_for(p._free.get(), 6)
    assert slot.proc is None  # killed, to be respawned
    p._free.put_nowait(slot)
    await p.shutdown()


def test_the_worker_disables_core_dumps():
    import subprocess
    import sys

    code = (
        "import resource, runpy; "
        f"m = runpy.run_path({str(extract_pool.WORKER)!r}, run_name='not_main'); "
        "m['_limit_memory'](); print(resource.getrlimit(resource.RLIMIT_CORE))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "(0, 0)"


def test_kill_now_kills_and_reaps():
    async def start():
        p = ExtractPool(size=1)
        await _warm(p)
        return p, p.live_workers()[0]

    loop = asyncio.new_event_loop()
    try:
        p, proc = loop.run_until_complete(start())
        p.kill_now()
        loop.run_until_complete(asyncio.wait_for(proc.wait(), 5))
        assert proc.returncode is not None
    finally:
        loop.close()
