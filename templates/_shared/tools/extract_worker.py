"""Vendored from Zerolag's services/zerolag/zerolag/tools/extract_worker.py: keep identical (templates/test_vendored_tools.py checks).

Page-extraction worker process: runs trafilatura on decoded HTML sent over stdin.

Started by `extract_pool` as `python -I extract_worker.py` with an empty environment.
Protocol on stdin/stdout: frames of a 4-byte big-endian length then UTF-8 JSON.
  worker -> parent: {"ready": true} once, after importing trafilatura
  parent -> worker: {"html": str, "url": str}
  worker -> parent: {"title": str, "text": str} or null (nothing extracted)
The worker exits on EOF. trafilatura/lxml can be very slow or memory-hungry on hostile
pages, so this process is disposable: the parent kills it on timeout. On Linux it also
caps its own address space; on every platform it caps CPU seconds per job.
"""

import json
import os
import resource
import struct
import sys
import warnings

ADDRESS_SPACE_BYTES = 512 * 1024 * 1024
CPU_SECONDS_PER_JOB = 10


def _limit_memory() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # a crash leaves no page data on disk
    if sys.platform.startswith("linux"):  # macOS doesn't enforce RLIMIT_AS
        resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES))


def _cpu_budget() -> None:
    """RLIMIT_CPU counts the whole process lifetime; give each job its own budget."""
    usage = resource.getrusage(resource.RUSAGE_SELF)
    soft = int(usage.ru_utime + usage.ru_stime) + CPU_SECONDS_PER_JOB
    _, hard = resource.getrlimit(resource.RLIMIT_CPU)
    if hard != resource.RLIM_INFINITY:
        soft = min(soft, hard)
    resource.setrlimit(resource.RLIMIT_CPU, (soft, hard))


def _write(out, obj) -> None:
    data = json.dumps(obj).encode("utf-8")
    out.write(struct.pack(">I", len(data)) + data)
    out.flush()


def _read(inp):
    head = inp.read(4)
    if len(head) < 4:
        return None
    (n,) = struct.unpack(">I", head)
    data = inp.read(n)
    if len(data) < n:
        return None
    return json.loads(data)


def main() -> None:
    _limit_memory()
    out = os.fdopen(os.dup(1), "wb")  # the protocol channel
    os.dup2(2, 1)  # anything a library prints goes to stderr, not into the protocol
    inp = sys.stdin.buffer
    warnings.filterwarnings("ignore")
    import trafilatura

    _write(out, {"ready": True})
    while True:
        job = _read(inp)
        if job is None:
            return
        _cpu_budget()
        try:
            doc = trafilatura.bare_extraction(
                job["html"], url=job["url"], with_metadata=True, include_comments=False
            )
        except Exception:  # noqa: BLE001 — any extractor failure means "nothing extracted"
            doc = None
        if doc is None or not (doc.text or "").strip():
            _write(out, None)
        else:
            _write(out, {"title": (doc.title or "").strip(), "text": doc.text.strip()})


if __name__ == "__main__":
    main()
