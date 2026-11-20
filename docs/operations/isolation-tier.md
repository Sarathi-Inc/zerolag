# The sandbox isolation tier

Which runtime agent sandboxes use, why, what it costs, and what risk remains ([ADR 0010](../adr/0010-agent-packages-and-sandboxes.md) §5 and §9, #116). The threats and the tests behind this are in [`docs/security/sandbox-threat-model.md`](../security/sandbox-threat-model.md).

## The decision

| Deployment | Tier | Setting |
| --- | --- | --- |
| **Multi-tenant** (the default) | **gVisor**, `runsc`, registered with `--oci-seccomp` | `SANDBOX_RUNTIME=runsc` |
| Single-tenant, or development (macOS has no gVisor) | Hardened runc | `SANDBOX_RUNTIME=runc`, plus `SANDBOX_MULTI_TENANT=0` |
| Multi-tenant on hardened runc | Only with a recorded risk acceptance | `SANDBOX_ACCEPT_SHARED_KERNEL=1`, which the launcher logs at start |
| Higher-risk tenants | MicroVMs (Kata, Firecracker) | Not yet: the next tier, evaluated when needed |

The launcher enforces this. A missing runtime is refused, as is runsc without `--oci-seccomp`, and a shared kernel in multi-tenant mode without the acceptance. It never falls back silently.

**The egress proxy runs on hardened runc in both tiers** (`SANDBOX_EGRESS_RUNTIME`).
- It's our platform code: Smokescreen and a small wrapper. It runs under the full baseline: non-root, no capabilities, read-only, the tightened seccomp profile, 64 MB of memory.
- It has to resolve outside names, and Docker's embedded resolver doesn't work inside gVisor.
- Sandboxes reach it by address, so they need no DNS at all.

## Installing gVisor

```bash
# A pinned release, checked against its published SHA-256 (as CI does: .github/workflows/ci.yml)
curl -fsSL -o gvisor.tar.bz2 https://github.com/google/gvisor/releases/download/release-20261102.0/gvisor-x86_64.tar.bz2
echo "6f6b1a8f0f4665a403238135167d0d990bfaeaff5544abf68f5e0d822b35484a  gvisor.tar.bz2" | sha256sum -c -
sudo mkdir -p /opt/gvisor && sudo tar -xjf gvisor.tar.bz2 -C /opt/gvisor
sudo /opt/gvisor/runsc install -- --oci-seccomp   # without it, gVisor ignores the seccomp profile
sudo systemctl reload docker
```

**Why `--oci-seccomp` matters.** Without it, gVisor doesn't apply a container's seccomp profile. The escape tests found this: under plain `runsc`, a sandbox could create a user namespace that the profile forbids. With the flag, it's refused, like everything else the profile denies.

## Evidence

On every pull request, CI runs:
- **On hardened runc:**
  - the sandbox, escape and egress tests, and whole runs in real sandboxes;
  - the GitHub piece through the egress proxy;
  - the Notes MCP server over stdio.
- **On gVisor**, in the `sandbox-gvisor` job: all of the above.
- **The benchmark below**, of runc and of gVisor.

**All of it passes on both tiers**, with one difference in how gVisor behaves. Under runc, a fork bomb stops at the 128-process limit and the sandbox carries on. Under gVisor the whole sandbox ends instead: its user-space kernel runs inside the same limit. That still meets the requirement, since the sandbox is stopped and its neighbour is unaffected, and the next call gets a new sandbox.

**Compatibility.** Under gVisor, all of these work:
- the piece runtime, with its worker threads and Node's permission model;
- the GitHub piece through the proxy, to the real API;
- the Python MCP host and the Notes server;
- Smokescreen, on runc;
- the gateway.

## The benchmark

`scripts/sandbox_benchmark.py`, on a GitHub-hosted runner (2 vCPUs, x86_64), from CI run `44693624766`. It uses the real launcher, gateway, egress proxy and a signed `issue-escalation` package. Each sandbox start includes:
- creating the sandbox's network;
- starting and connecting its proxy;
- starting the sandbox;
- waiting for its health check.

| | Hardened runc | gVisor | gVisor's cost |
| --- | --- | --- | --- |
| Cold start, p50 / p95 | 1.81 s / 2.19 s | 2.61 s / 3.02 s | +0.8 s |
| 5 starts at once, wall time | 7.5 s | 12.0 s | +4.5 s |
| Warm call, p50 / p95 (gateway → sandbox → back) | 2.2 ms / 4.1 ms | 2.9 ms / 3.8 ms | +0.7 ms at p50 |
| Calls per second, one client | 377 | 325 | −14% |
| Memory per sandbox (+ its proxy) | 36 MB (+3 MB) | 56 MB (+3 MB) | +20 MB |
| Boot hangs | none in 30 starts | none in 30 starts | |

Locally (macOS, OrbStack, runc only), a cold start was 0.7 s and five concurrent starts took 1.0 s. CI's figures are higher on a smaller, shared machine; compare the two columns, not the absolutes.

**Why the cost is acceptable:**
- **A sandbox starts once per run, lazily,** and is reused for every call in that run. So the 0.8 s is paid once per run, on its first connector call.
- **Calls inside a running sandbox are under a millisecond slower.** That's small beside a provider's own latency, typically 100 ms or more.
- **Memory: 20 MB more per concurrent run** is the largest cost at scale. Plan host memory on about 60 MB per active run, plus each MCP server's.
- **Concurrent starts are mostly the Docker daemon's,** since it serialises network creation, and gVisor adds to it. Spread bursts over workers' hosts, and watch start latency.

## Residual risks

These are accepted for the release gate.
1. **A gVisor or host-kernel vulnerability** reachable from gVisor's own system calls. Mitigations:
   - the tightened seccomp profile applies inside gVisor too (`--oci-seccomp`);
   - gVisor's own host-side filter;
   - keep `runsc` current, and move high-risk tenants to microVMs.
2. **On hardened runc** (single-tenant, or by acceptance): any exploitable kernel bug in an allowed system call is a host escape. That is why multi-tenant installs don't use it by default.
3. **The egress proxy on runc** handles input from sandboxes, though only a CONNECT line. A Smokescreen bug would give an attacker a container that is non-root, has no capabilities, and is read-only, with a route only to the internet, on the shared kernel. Keep Smokescreen current; Trivy scans its image in CI.
4. **Code that escapes the piece runtime sees its own run's secrets:** the current call's access token and the sandbox's token. By design these are the run's own: a sandbox per run, access tokens only.
5. **An allowed host is still a channel** for data the run holds.
6. **Fairness is per sandbox, not per tenant,** until the gateway's admission limits (phase 6).
7. **Docker's address pools** cap the number of sandbox networks per host. Size `default-address-pools` for the expected concurrency.

**Review this record** when gVisor, Docker or the baseline changes, and at least every release. CI re-measures on every pull request; the run's `sandbox-benchmark` artifact holds the numbers.
