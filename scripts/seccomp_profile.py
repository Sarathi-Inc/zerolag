"""Generate the sandbox seccomp profile (ADR 0010 §5, #116).

It is Docker's default profile (moby/profiles, Apache-2.0), pinned by commit and
SHA-256, tightened:

* **No reading or writing other processes' memory:** `ptrace`, `process_vm_readv` and
  `process_vm_writev` are denied outright. The default allows them on kernels >= 4.8.
* **Nothing that needs a capability.** Sandboxes drop every capability, so the
  default's capability-gated rules never apply; they're removed, so a capability
  added by mistake later still can't reach them (mount, unshare, setns, bpf,
  perf_event_open, module loading, ...).
* **No packet or key-management sockets:** `AF_PACKET` and `AF_KEY` are removed from the
  socket families allowed. (Raw sockets also need CAP_NET_RAW, which is dropped.)

    uv run python scripts/seccomp_profile.py           # writes the profile
    uv run python scripts/seccomp_profile.py --check   # CI: the committed one is current
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

COMMIT = "4b8214fc4971e06172938a1f1554ccff6647ee80"  # moby/profiles tag seccomp/v0.3.0
URL = f"https://raw.githubusercontent.com/moby/profiles/{COMMIT}/seccomp/default.json"
SHA256 = "6416b47770785a41ac59073cdc77d9fe98517df2799dc83ef207e622de3053f6"
OUT = Path(__file__).resolve().parents[1] / "packages/sandbox/src/agent_sandbox/seccomp.json"

DENIED = {"ptrace", "process_vm_readv", "process_vm_writev"}
AF_KEY, AF_PACKET = 15, 17


def fetch() -> bytes:
    with urllib.request.urlopen(URL, timeout=30) as response:
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != SHA256:
        raise SystemExit(f"{URL}: SHA-256 {digest}, expected {SHA256}")
    return data


def tighten(profile: dict[str, Any]) -> dict[str, Any]:
    rules = []
    for rule in profile["syscalls"]:
        if rule.get("includes", {}).get("caps"):
            continue  # needs a capability, and sandboxes have none
        if rule["action"] == "SCMP_ACT_ALLOW":
            names = [n for n in rule["names"] if n not in DENIED]
            if not names:
                continue
            if names == ["socket"] and _family(rule) in (AF_KEY, AF_PACKET):
                continue
            rule = {**rule, "names": names}
        rules.append(rule)
    return {**profile, "syscalls": rules}


def _family(rule: dict[str, Any]) -> int | None:
    for arg in rule.get("args") or []:
        if arg.get("index") == 0 and arg.get("op") == "SCMP_CMP_EQ":
            return int(arg["value"])
    return None


def render(profile: dict[str, Any]) -> str:
    return json.dumps(profile, indent=1, sort_keys=True) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the profile is stale")
    args = parser.parse_args()
    text = render(tighten(json.loads(fetch())))
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            sys.exit(f"{OUT} is out of date: run scripts/seccomp_profile.py")
        print(f"{OUT.name} is current")
        return
    OUT.write_text(text)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
