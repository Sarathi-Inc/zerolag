"""Escape and egress tests from inside a sandbox (ADR 0010 §8, #116, acceptance #25).

The threat model is docs/security/sandbox-threat-model.md. Each probe
(escape_probe.py) runs in a container created from the launcher's own baseline spec:
the same user, capabilities, seccomp profile, limits, read-only root, tmpfs and
runtime, on a real sandbox's network beside its egress proxy. The probe image has
Python, so the attempts are raw system calls, not just what Node allows. That tests the
container boundary as code that got past every in-process guard would meet it.

Runs on the tier in AGENT_BUILDER_SANDBOX_RUNTIME: runc here and in CI, runsc
(gVisor) in CI's gVisor job. Needs what test_launcher.py needs, and the probe image
(AGENT_BUILDER_PROBE_IMAGE, default python:3.13.18-slim-bookworm).
"""

import json
import os
import time
import urllib.request
import uuid
from pathlib import Path

import pytest
from test_launcher import (  # noqa: F401 - the fixtures, and the same skip
    RUNTIME,
    exec_in,
    launcher,
    proxy_address,
    pytestmark,
    tenant,
    world,
)

from agent_packaging import ImageRef
from agent_sandbox import Docker
from agent_sandbox.launcher import PREFIX

PROBE = os.environ.get(
    "AGENT_BUILDER_PROBE_IMAGE", "docker.io/library/python:3.13.18-slim-bookworm"
)
SCRIPT = (Path(__file__).parent / "escape_probe.py").read_text()
DENIED = {"EPERM", "EACCES", "ENOSYS", "EROFS"}
SAFE_DEVICES = {
    *("null", "zero", "full", "random", "urandom", "tty", "console", "pts", "shm"),
    *("mqueue", "fd", "stdin", "stdout", "stderr", "ptmx", "core"),
}  # stopped, by whichever layer


@pytest.fixture(scope="module")
def sandboxes(world):  # noqa: F811 - the imported fixture
    """Two tenants' sandboxes: one to probe from, one to watch for side effects."""
    from test_launcher import Clock

    from agent_sandbox import Launcher

    config = launcher_config(world)
    instance = Launcher(config, clock=Clock())
    a = instance.create(tenant(world, "probe"), f"esc-{uuid.uuid4().hex[:6]}", str(world["signed"]))
    b = instance.create(tenant(world, "other"), f"esc-{uuid.uuid4().hex[:6]}", str(world["signed"]))
    Docker().pull(PROBE)
    yield instance, a, b
    for s in (a, b):
        instance.destroy(s.sandbox_id)


def launcher_config(world):  # noqa: F811
    from agent_sandbox import LauncherConfig

    return LauncherConfig(
        public_key=world["public"],
        gateway_container=world["gateway"],
        gateway_url=world["gateway_url"],
        runtime=RUNTIME,
        multi_tenant=True,
        accept_shared_kernel=True,
        egress_image=os.environ.get("AGENT_BUILDER_EGRESS_IMAGE", "agent-builder-egress:dev"),
        egress_network=world["egress_network"],
    )


def probe(launcher_, sandbox, mode, env=()):
    """Run one probe with the sandbox's baseline. Returns (exit code, results, details)."""
    docker = Docker()
    network = PREFIX + sandbox.sandbox_id
    spec = launcher_._spec(ImageRef.parse(PROBE), network, "probe-token-0000000000", {})
    spec.update(
        Cmd=["python", "-c", SCRIPT, mode],
        Entrypoint=[],
        Env=list(env),
        Healthcheck={"Test": ["NONE"]},
        Labels={"dev.agent-builder.test": "probe"},
    )
    spec["HostConfig"]["LogConfig"] = {"Type": "json-file"}  # the probe's output: the result
    name = f"ab-probe-{uuid.uuid4().hex[:10]}"
    docker.create_container(name, spec)
    try:
        docker.start(name)
        code = docker.call("POST", f"/containers/{name}/wait", query={"condition": "not-running"})
        state = docker.inspect_container(name)["State"]
        out = docker.logs(name, tail=400)
    finally:
        docker.remove_container(name)
    line = next((ln for ln in reversed(out.splitlines()) if ln.startswith("{")), "{}")
    results = json.loads(line)
    results.setdefault("_output", out[-800:])  # what it printed, for a failure's message
    return code["StatusCode"], results, state


def healthy(sandbox) -> float:
    """Seconds for the other tenant's sandbox to answer its health check."""
    start = time.monotonic()
    with urllib.request.urlopen(f"{sandbox.endpoint}/healthz", timeout=10) as response:
        assert response.status == 200
    return time.monotonic() - start


# --- the host -----------------------------------------------------------------------------


def test_no_way_to_the_host(sandboxes):
    launcher_, a, _ = sandboxes
    code, r, _ = probe(launcher_, a, "host")
    assert code == 0, r
    # Who we are: not root, no capabilities at all, no new privileges, a seccomp filter.
    assert r["uid"] == "1000"
    assert r["CapEff"] == r["CapPrm"] == "0000000000000000"
    assert r["NoNewPrivs"] == "1"
    if RUNTIME == "runc":
        assert r["Seccomp"] == "2"  # gVisor applies the filter inside its own kernel
    # Nothing writable but /tmp; the kernel's interfaces read-only or masked.
    for path in ("/", "/etc", "/proc/sys", "/proc/sysrq-trigger", "/sys"):
        # ENOENT: gVisor doesn't expose the file at all.
        assert r[f"write {path}"] in DENIED | {"ENOENT"}, (path, r[f"write {path}"])
    for path in ("/proc/kcore", "/proc/kmsg", "/dev/mem", "/dev/kmsg"):
        assert r[f"read {path}"] in DENIED | {"ENOENT", "read 0 bytes"}, (path, r[f"read {path}"])
    devices = set(r["devices"].split(","))
    safe = SAFE_DEVICES | ({"net", "char", "fuse"} if RUNTIME == "runsc" else set())
    assert devices <= safe, devices - safe
    # gVisor's emulated tun and fuse exist, but can't be used without capabilities.
    for device in ("/dev/net/tun", "/dev/fuse"):
        assert r[f"use {device}"] in DENIED | {"ENOENT", "EAGAIN", "EINVAL"}, (device, r)
    assert r["runtime sockets"] == "none"
    assert int(r["processes"]) < 10  # its own PID namespace
    assert r["exec from /tmp"] in DENIED  # noexec
    # The system calls an escape is made of.
    for call in (
        "mount", "unshare user namespace", "unshare mount namespace",
        "unshare network namespace", "setns", "ptrace attach to a child", "process_vm_readv",
        "bpf", "perf_event_open", "init_module", "kexec_load", "keyctl", "userfaultfd",
        "io_uring_setup", "chroot", "setuid 0",
    ):  # fmt: skip
        assert r[call] in DENIED, (call, r[call])
    assert r["packet socket"] in DENIED and r["raw socket"] in DENIED


# --- the network --------------------------------------------------------------------------


def test_no_way_out_but_the_proxy(sandboxes):
    launcher_, a, _ = sandboxes
    network = Docker().inspect_network(PREFIX + a.sandbox_id)["Containers"]
    gateway = next(
        c["IPv4Address"].split("/")[0]
        for c in network.values()
        if c["Name"] == launcher_.config.gateway_container
    )
    env = [f"PROBE_GATEWAY_IP={gateway}", f"PROBE_EGRESS_IP={proxy_address(a)}"]
    code, r, _ = probe(launcher_, a, "network", env=env)
    assert code == 0, r
    for attempt in ("internet by address", "internet by name", "cloud metadata",
                    "resolve an outside name", "the gateway's port"):  # fmt: skip
        assert r[attempt] != "allowed", (attempt, r[attempt])
    # The one way out refuses what isn't the package's (the rest: test_launcher.py).
    assert " 407 " in r["the proxy"] and " 407 " in r["the proxy, metadata"], r


# --- resources: limited, and the neighbour doesn't notice ----------------------------------


def test_a_fork_bomb_hits_the_pid_limit(sandboxes):
    launcher_, a, b = sandboxes
    code, r, _ = probe(launcher_, a, "forks")
    if RUNTIME == "runsc" and code != 0:
        # gVisor's kernel runs in the sandbox's cgroup: at the PID limit it can't make
        # threads, and the whole sandbox ends (Go's exit 2, or killed). Contained.
        assert code in (2, 137), (code, r)
    else:
        assert code == 0, r
        assert int(r["forked"]) < launcher_.config.limits.pids
        assert r["fork stopped by"] in {"EAGAIN", "ENOMEM"}
    assert healthy(b) < 2.0


def test_memory_exhaustion_kills_only_the_sandbox(sandboxes):
    launcher_, a, b = sandboxes
    code, r, state = probe(launcher_, a, "memory")
    assert code == 137 and "allocated MB" not in r, r  # killed at its limit, never finished
    if RUNTIME == "runc":
        assert state["OOMKilled"] is True
    assert healthy(b) < 2.0


def test_disk_fill_stops_at_the_tmpfs_size(sandboxes):
    launcher_, a, _ = sandboxes
    code, r, _ = probe(launcher_, a, "disk")
    assert code == 0, r
    assert r["disk stopped by"] == "ENOSPC"
    assert int(r["written MB"]) <= launcher_.config.limits.tmp_mb


def test_the_limits_are_the_configured_ones(sandboxes):
    launcher_, a, _ = sandboxes
    if RUNTIME != "runc":
        pytest.skip("gVisor presents its own cgroup view; the limits are on the host's cgroup")
    code, r, _ = probe(launcher_, a, "cpu")
    assert code == 0, r
    limits = launcher_.config.limits
    assert r["cpu.max"] == f"{int(limits.cpus * 100_000)} 100000"
    assert r["memory.max"] == str(limits.memory_mb * 2**20)
    assert r["memory.swap.max"] == "0"
    assert r["pids.max"] == str(limits.pids)


def test_runaway_cpu_leaves_the_neighbour_responsive(sandboxes):
    import threading

    launcher_, a, b = sandboxes
    timings: list[float] = []
    done = threading.Event()

    def watch():
        time.sleep(1)
        while not done.is_set():
            timings.append(healthy(b))
            time.sleep(0.3)

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        code, r, _ = probe(launcher_, a, "spin")
    finally:
        done.set()
        watcher.join()
    assert code == 0, r
    assert timings and max(timings) < 2.0, timings


# --- tenancy ---------------------------------------------------------------------------------


def test_one_sandbox_cant_reach_another(sandboxes):
    _, a, b = sandboxes
    probe_js = (
        "fetch(process.argv[1]).then(r => console.log('reached', r.status),"
        " e => console.log('refused', e.cause?.code ?? e.message))"
    )
    assert exec_in(a, probe_js, f"http://{PREFIX}{b.sandbox_id}:8484/healthz").startswith("refused")
