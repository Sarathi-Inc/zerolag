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

r = asyncio.run(web.read_page({"url": "https://www.example.com/"},
                              ToolContext(public_http=factory, resolver=res)))
print("RESULT", r.ok, r.error, (r.result or {}).get("truncated"), len((r.result or {}).get("text", "")))
"""


def _rss_mb(pid: int) -> float:
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(pid)], check=False, capture_output=True, text=True
    )
    return int(out.stdout.strip() or 0) / 1024  # ps reports KiB on macOS and Linux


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
