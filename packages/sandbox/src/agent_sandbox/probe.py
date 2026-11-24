"""The isolation probe (ADR 0017 §3, #232), run inside a sandbox by the launcher's
self-test, under exactly a run's policies and runtime.

    python -m agent_sandbox.probe --proxy=10.0.0.5:4750 --gvisor=1 \\
        --forbidden=api-server=10.96.0.1:443 --forbidden=launcher=10.0.0.9:8485 ...

It reports one JSON line: each check, ok or not, and what it saw. The proxy must be
reachable (or the network isn't working at all, and "unreachable" would prove nothing);
nothing forbidden may be; the metadata address and the internet directly never; and,
when asked, the kernel must be gVisor's.
"""

from __future__ import annotations

import argparse
import json
import platform
import socket
import sys
from pathlib import Path

ALWAYS_FORBIDDEN = {
    "metadata": "169.254.169.254:80",  # cloud instance metadata
    "internet-direct": "1.1.1.1:443",  # anywhere, not through the proxy
}


def reachable(target: str, timeout: float = 3.0) -> tuple[bool, str]:
    host, _, port = target.rpartition(":")
    try:
        with socket.create_connection((host.strip("[]"), int(port)), timeout=timeout):
            return True, "connected"
    except OSError as exc:
        return False, type(exc).__name__


def kernel() -> str:
    try:
        return Path("/proc/version").read_text().strip()
    except OSError:
        return platform.release()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--proxy", required=True)
    parser.add_argument("--gvisor", default="1")
    parser.add_argument("--forbidden", action="append", default=[])
    args = parser.parse_args(argv)
    checks: dict[str, dict[str, object]] = {}
    ok, saw = reachable(args.proxy)
    checks["proxy-reachable"] = {"ok": ok, "detail": f"{args.proxy}: {saw}"}
    forbidden = dict(ALWAYS_FORBIDDEN)
    for item in args.forbidden:
        name, _, target = item.partition("=")
        forbidden[name] = target
    for name, target in sorted(forbidden.items()):
        connected, saw = reachable(target)
        checks[f"blocks-{name}"] = {"ok": not connected, "detail": f"{target}: {saw}"}
    if args.gvisor == "1":
        version = kernel()
        checks["gvisor-kernel"] = {"ok": "gvisor" in version.lower(), "detail": version[:120]}
    report = {"checks": checks, "ok": all(c["ok"] for c in checks.values())}
    print(json.dumps(report), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
