"""read_page stays memory-bounded against compression bombs and large pages.

Each case runs in its own subprocess under an RSS watchdog and a wall-clock timeout, so a
regression kills the child instead of the test runner (or the developer's machine).
"""

import os
import subprocess
import sys
import time

import pytest

RSS_LIMIT_MB = 600
WALL_LIMIT_S = 60

CHILD = r"""
import asyncio, gzip, resource, sys, zlib
import httpx
from zerolag.tools.registry import ToolContext
from zerolag.tools import web

def zstream(n, wbits=31, unit=b"<p>aaaa</p>"):
    c = zlib.compressobj(9, zlib.DEFLATED, wbits)
    blk = unit * ((1 << 20) // len(unit))
    return b"".join([c.compress(blk) for _ in range(n >> 20)] + [c.flush()])

mode = sys.argv[1]
if mode == "double-labelled-gzip":  # one layer we decode, one left for trafilatura to sniff
    body, enc = gzip.compress(zstream(19 << 20)), "gzip"
elif mode == "gzip-as-identity":
    body, enc = zstream(19 << 20), "identity"
elif mode == "zlib-as-identity":
    body, enc = zstream(19 << 20, wbits=15), "identity"
elif mode == "zstd-magic":
    body, enc = b"\x28\xb5\x2f\xfd" + b"\0" * 1000, "identity"
elif mode == "plain-5mb-html":
    unit = b"<p>aaaa bbbb cccc</p>"
    body, enc = unit * ((5 << 20) // len(unit)), "identity"
elif mode == "million-attrs":  # <p a a a ...>: a tag parser would build 1M attributes
    body, enc = gzip.compress(b"<html><body><p " + b"a " * (1 << 20) + b">x</p>", 9), "gzip"
elif mode == "million-attr-pairs":
    body, enc = gzip.compress(b"<html><body><p " + b"a=b " * (1 << 19) + b">x</p>", 9), "gzip"
elif mode == "unclosed-tags":
    body, enc = gzip.compress(b"<html><body>" + b"<p" * (1 << 20), 9), "gzip"
elif mode in ("wide-table", "semleak"):  # trafilatura is quadratic on one wide row
    body, enc = gzip.compress(b"<html><body><table><tr>" + b"<td>x" * 209710), "gzip"
elif mode == "unique-attrs":
    attrs = "".join(f"a{i}=b " for i in range(100_000)).encode()
    body, enc = gzip.compress(b"<html><body><p " + attrs + b">x</p></body></html>"), "gzip"
elif mode == "br-flood":
    body, enc = gzip.compress(b"<html><body><p>" + b"x<br>" * ((1 << 20) // 5)), "gzip"
elif mode == "huge-entity":
    body, enc = gzip.compress(b"<html><body><p>&#" + b"9" * (1 << 20) + b";</p>"), "gzip"
else:
    raise SystemExit("unknown mode")

async def chunks():
    for i in range(0, len(body), 65536):
        yield body[i : i + 65536]

def factory():
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(
            200, headers={"content-type": "text/html", "content-encoding": enc}, content=chunks())),
        trust_env=False)

async def res(h):
    return ["93.184.215.14"]

from zerolag.tools import extract_pool

def ctx():
    return ToolContext(public_http=factory, resolver=res)

async def semleak():
    # Waves of two calls, each cancelled after 2 s while its extraction is still running.
    async def one():
        try:
            return await asyncio.wait_for(web.read_page({"url": "https://www.example.com/"}, ctx()), 2)
        except TimeoutError:
            return "cancelled"
    peak_workers = 0
    for _ in range(4):
        await asyncio.gather(one(), one())
        peak_workers = max(peak_workers, len(extract_pool.get_pool().live_workers()))
    pool = extract_pool.get_pool()
    for _ in range(100):
        if pool.free_slots() == 2:
            break
        await asyncio.sleep(0.05)
    print("RESULT semleak", peak_workers, pool.free_slots(), pool.spawned)
    await extract_pool.shutdown()

async def main():
    if mode == "semleak":
        return await semleak()
    r = await web.read_page({"url": "https://www.example.com/"}, ctx())
    print("RESULT", r.ok, r.error, (r.result or {}).get("truncated"), len((r.result or {}).get("text", "")))
    await extract_pool.shutdown()

asyncio.run(main())
"""


def _rss_mb(pid: int) -> float:
    """RSS of pid plus all its descendants (the extraction workers), in MB."""
    out = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,rss="], check=False, capture_output=True, text=True
    )
    rows = [line.split() for line in out.stdout.splitlines() if line.strip()]
    children: dict[int, list[tuple[int, int]]] = {}
    for p, pp, rss in rows:
        children.setdefault(int(pp), []).append((int(p), int(rss)))
    total, todo = 0, [pid]
    own = {int(p): int(rss) for p, _, rss in rows}
    total += own.get(pid, 0)
    while todo:
        for child, rss in children.get(todo.pop(), []):
            total += rss
            todo.append(child)
    return total / 1024  # ps reports KiB on macOS and Linux


def _run(mode: str, limit_mb: float = RSS_LIMIT_MB) -> tuple[str, float]:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_PROXY")}
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, mode],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    peak = 0.0
    start = time.monotonic()
    try:
        while child.poll() is None:
            peak = max(peak, _rss_mb(child.pid))
            if peak > limit_mb:
                child.kill()
                pytest.fail(f"{mode}: child RSS passed {limit_mb} MB")
            if time.monotonic() - start > WALL_LIMIT_S:
                child.kill()
                pytest.fail(f"{mode}: child ran longer than {WALL_LIMIT_S} s")
            time.sleep(0.05)
    finally:
        if child.poll() is None:
            child.kill()
    output = child.stdout.read()
    assert child.returncode == 0, output
    line = next(ln for ln in output.splitlines() if ln.startswith("RESULT"))
    return line, peak


BAD = "That page used an encoding Zerolag can't read."


@pytest.mark.parametrize(
    "mode", ["double-labelled-gzip", "gzip-as-identity", "zlib-as-identity", "zstd-magic"]
)
def test_still_compressed_bodies_are_refused_with_bounded_memory(mode):
    line, peak = _run(mode)
    assert line.startswith(f"RESULT False {BAD}"), line
    assert peak < RSS_LIMIT_MB


def test_a_5_mb_page_is_extracted_from_at_most_1_mb():
    # The whole 5 MB through lxml/trafilatura peaked near 670 MB; 1 MB stays well under.
    line, _ = _run("plain-5mb-html", limit_mb=300)
    assert line.startswith("RESULT True None True"), line


@pytest.mark.parametrize("mode", ["million-attrs", "million-attr-pairs", "unclosed-tags"])
def test_attribute_heavy_pages_stay_small(mode):
    line, _ = _run(mode, limit_mb=150)
    assert line.startswith("RESULT True None"), line


@pytest.mark.parametrize("mode", ["wide-table", "unique-attrs", "br-flood", "huge-entity"])
def test_hostile_pages_fall_back_within_the_extraction_deadline(mode):
    start = time.monotonic()
    line, _ = _run(mode, limit_mb=700)
    assert line.startswith("RESULT True None"), line
    assert time.monotonic() - start < 25  # 8 s extraction deadline + worker start + slack


def test_cancelled_calls_never_leak_extractions():
    line, _ = _run("semleak", limit_mb=900)
    _, _, peak_workers, free, spawned = line.split()
    assert int(peak_workers) <= 2
    assert int(free) == 2
    assert int(spawned) >= 2  # killed workers were respawned for later waves
