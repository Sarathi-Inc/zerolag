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
