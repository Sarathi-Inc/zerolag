"""Benchmark the sandbox tier: hardened runc against gVisor (ADR 0010 §9, #116).

For one runtime, with the real launcher, gateway, egress proxy and a signed package:

* cold start: `create` of a fresh sandbox, sequentially (p50, p95, max);
* concurrent starts: several `create`s at once (the reported gVisor boot hangs);
* warm call latency and calls per second: a call through the gateway into the piece
  runtime on a running sandbox (`/healthz`: the round trip, without a provider);
* memory per sandbox: the sandbox and its proxy, as the runtime reports it.

    uv run python scripts/sandbox_benchmark.py --runtime runc --out runc.json

Needs Docker, a registry (AGENT_BUILDER_REGISTRY), OpenBao (AGENT_BUILDER_OPENBAO_ADDR,
_TOKEN), cosign, the built pieces, and the images the sandbox tests use.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

from agent_packaging import Cosign, ImageRef, OpenBaoKey, Registry, build, push, tools
from agent_sandbox import Docker, Launcher, LauncherConfig
from agent_sandbox.launcher import EGRESS_PREFIX, PREFIX
from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]


def sh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), capture_output=True, text=True, timeout=300, check=True)  # noqa: S603


def bao(addr: str, token: str, method: str, path: str, body: Any = None) -> Any:
    request = urllib.request.Request(  # noqa: S310 - the operator's OpenBao
        f"{addr}/v1/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"X-Vault-Token": token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        raw = response.read()
    return json.loads(raw) if raw else {}


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


def summary(values: list[float]) -> dict[str, float]:
    return {
        "p50": round(pct(values, 50), 3),
        "p95": round(pct(values, 95), 3),
        "max": round(max(values), 3),
        "n": len(values),
    }


def setup(scope: str) -> tuple[ImageRef, str]:
    """A signed issue-escalation package on the slim base. Returns it and the public key."""
    registry_host = os.environ["AGENT_BUILDER_REGISTRY"]
    base = os.environ.get("AGENT_BUILDER_SANDBOX_BASE", "agent-builder-piece-runtime-base:dev")
    tag = f"{registry_host}/{scope}/runtime-base:bench"
    sh("docker", "tag", base, tag)
    sh("docker", "push", "-q", tag)
    registry = Registry(registry_host)
    _, _, digest = registry.get_manifest(ImageRef.parse(tag))
    arch = json.loads(sh("docker", "version", "--format", "{{json .Server}}").stdout)["Arch"]
    spec = yaml.safe_load((ROOT / "examples" / "issue-escalation.yaml").read_text())
    ref = push(
        build(
            spec,
            catalog=load_catalog(ROOT / "connectors" / "catalog"),
            pieces_lock=ROOT / "connectors" / "pieces.lock",
            pieces_dir=ROOT / "runtime" / "piece-runtime" / "pieces",
            pieces_meta=ROOT / "connectors" / "pieces",
            base=ImageRef.parse(tag).at(digest),
            target=ImageRef(registry_host, f"{scope}/issue-escalation"),
            registry=registry,
            platform=f"linux/{arch}",
        ),
        registry,
    )
    addr, token = (
        os.environ["AGENT_BUILDER_OPENBAO_ADDR"],
        os.environ["AGENT_BUILDER_OPENBAO_TOKEN"],
    )
    mounts = bao(addr, token, "GET", "sys/mounts")
    if "transit/" not in mounts.get("data", mounts):
        bao(addr, token, "POST", "sys/mounts/transit", {"type": "transit"})
    key_name = f"agent-packages-{scope}"
    bao(addr, token, "POST", f"transit/keys/{key_name}", {"type": "ecdsa-p256"})
    key = OpenBaoKey(key_name, addr, token)
    cosign = Cosign(tools.cosign())
    cosign.sign(ref, key)
    return ref, cosign.public_key(key)


def memory_mb(container: str) -> float:
    stats = Docker().call("GET", f"/containers/{container}/stats", query={"stream": "false"})
    usage = stats.get("memory_stats", {})
    cache = usage.get("stats", {}).get("inactive_file", 0)
    return round((usage.get("usage", 0) - cache) / 2**20, 1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runtime", default="runc")
    parser.add_argument("--starts", type=int, default=10, help="sequential cold starts")
    parser.add_argument("--concurrent", type=int, default=5, help="starts at once")
    parser.add_argument("--calls", type=int, default=200, help="warm calls")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    scope = f"bench-{uuid.uuid4().hex[:8]}"
    package, public = setup(scope)
    gateway = f"ab-bench-gateway-{scope}"
    image = os.environ.get("AGENT_BUILDER_SANDBOX_IMAGE", "agent-builder-sandbox:dev")
    sh("docker", "run", "-d", "--name", gateway, "-p", "127.0.0.1::8486", image)
    port = sh("docker", "port", gateway, "8486/tcp").stdout.strip().rsplit(":", 1)[1]
    launcher = Launcher(
        LauncherConfig(
            public_key=public,
            gateway_container=gateway,
            gateway_url=f"http://127.0.0.1:{port}",
            runtime=args.runtime,
            multi_tenant=False,
            egress_image=os.environ.get("AGENT_BUILDER_EGRESS_IMAGE", "agent-builder-egress:dev"),
            egress_network=f"ab-bench-egress-{scope}",
        )
    )
    tenant = f"{scope}-tenant"
    results: dict[str, Any] = {"runtime": args.runtime}
    try:
        launcher.create(tenant, "warm-up", str(package))  # pulls the images once

        cold = []
        for i in range(args.starts):
            start = time.monotonic()
            sandbox = launcher.create(tenant, f"cold-{i}", str(package))
            cold.append(time.monotonic() - start)
            launcher.destroy(sandbox.sandbox_id)
        results["cold_start_s"] = summary(cold)

        def start_one(i: int) -> float:
            start = time.monotonic()
            launcher.create(tenant, f"concurrent-{i}", str(package))
            return time.monotonic() - start

        wall = time.monotonic()
        with ThreadPoolExecutor(args.concurrent) as pool:
            starts = list(pool.map(start_one, range(args.concurrent)))
        results["concurrent_starts_s"] = {
            **summary(starts),
            "wall": round(time.monotonic() - wall, 3),
            "at_once": args.concurrent,
        }

        sandbox = launcher.create(tenant, "warm", str(package))
        latencies = []
        for _ in range(args.calls):
            start = time.monotonic()
            with urllib.request.urlopen(f"{sandbox.endpoint}/healthz", timeout=10) as response:  # noqa: S310
                response.read()
            latencies.append(time.monotonic() - start)
        results["warm_call_ms"] = summary([v * 1000 for v in latencies])
        results["calls_per_second"] = round(args.calls / sum(latencies), 1)

        time.sleep(2)  # settled
        results["memory_mb"] = {
            "sandbox": memory_mb(PREFIX + sandbox.sandbox_id),
            "egress_proxy": memory_mb(EGRESS_PREFIX + sandbox.sandbox_id),
        }
    finally:
        for container in Docker().containers("dev.agent-builder.sandbox"):
            if container["Labels"].get("dev.agent-builder.sandbox.tenant") == tenant:
                launcher.destroy(container["Labels"]["dev.agent-builder.sandbox.id"])
        subprocess.run(["docker", "rm", "-f", gateway], capture_output=True)  # noqa: S603, S607
        subprocess.run(  # noqa: S603
            ["docker", "network", "rm", f"ab-bench-egress-{scope}"],  # noqa: S607
            capture_output=True,
        )
    text = json.dumps(results, indent=2)
    print(text)
    if args.out:
        args.out.write_text(text + "\n")


if __name__ == "__main__":
    main()
