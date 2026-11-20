# agent-sandbox

The sandbox launcher and gateway ([ADR 0010](../../docs/adr/0010-agent-packages-and-sandboxes.md) §3-5, #113). Untrusted code (pieces, and later stdio MCP servers and skill code) runs in **one sandbox per execution**, started from the run's signed agent package.

```
worker ──▶ launcher (Docker socket)      create / get / destroy a run's sandbox
worker ──▶ gateway ──▶ sandbox network ──▶ ab-sbx-<id>:8484   /v1/run, /healthz
                       sandbox network ──▶ ab-egr-<id>:4750 ──▶ egress network ──▶ its hosts, :443
```

## The launcher

The only component with the container runtime's socket. For `create(tenant, execution, package@digest)`, it:
1. **Verifies the package:** checks the cosign signature against the configured public key, then opens the package and checks every file against its index. Anything unverified is refused before it's created.
2. **Takes the egress allow-list from the package's own catalog entries**, never from the caller.
3. **Pulls by digest** and creates an **internal network for this sandbox alone**: no route out, no published ports, no other sandbox on it. The gateway joins it.
4. **Starts the sandbox's egress proxy** (below) on that network, as `egress`, and on the egress network.
5. **Starts the container with the baseline**, then waits for it to be healthy. The baseline:
   - non-root (`1000:1000`), a read-only root filesystem, every capability dropped, and `no-new-privileges`;
   - Docker's default seccomp profile, tightened (`seccomp.json`, from `scripts/seccomp_profile.py`): no `ptrace` or `process_vm_*`, nothing that needs a capability, no packet or key sockets; never unconfined;
   - memory with no swap, CPU, PIDs and open files limited;
   - a noexec, size-limited `/tmp`, no mounts, and no logs kept.

**Creation is idempotent per execution.** The same tenant and execution always get the same sandbox, while it runs. It's refused if the package differs. A stopped or crashed sandbox is replaced: it owns no state.

**Destroying removes the container, its proxy, the network and the gateway's link to it**, then checks they're all gone. `collect()`, every 30 s in the service, destroys:
- sandboxes idle for 10 minutes (so a run waiting days for an approval holds nothing);
- sandboxes past their maximum lifetime (6 hours);
- stopped sandboxes, and sandboxes whose proxy stopped;
- networks and proxies left without a sandbox.

Anything younger than a start can take (the start timeout plus two minutes) is never treated as stopped or orphaned. A sandbox is made in steps (network, proxy, container), and another launcher on the same host may be in the middle of them.

All state is in labels, so a restarted launcher carries on, and several launchers can share a host.

### The isolation tier

| `SANDBOX_RUNTIME` | | |
| --- | --- | --- |
| `runsc` (default) | gVisor | The multi-tenant default, Linux only. It must be registered with `--oci-seccomp` (`runsc install -- --oci-seccomp`), or gVisor ignores the seccomp profile; the launcher refuses it otherwise. Benchmarked and threat-tested in CI: [`docs/operations/isolation-tier.md`](../../docs/operations/isolation-tier.md). |
| `runc` | A shared kernel, hardened | Refused in multi-tenant mode unless `SANDBOX_ACCEPT_SHARED_KERNEL=1`, a recorded risk acceptance the launcher logs at start. Development (macOS has no gVisor) and single-tenant installs. |

A runtime that isn't installed is refused at start: the launcher never falls back silently. The egress proxy runs on `runc` in both tiers (`SANDBOX_EGRESS_RUNTIME`): it's our platform code and must resolve DNS, which Docker's resolver can't serve inside gVisor, so sandboxes reach it by address.

The escape and egress tests (`tests/test_escape.py`) run probes with a sandbox's exact baseline, on both tiers, against the [threat model](../../docs/security/sandbox-threat-model.md).

## stdio MCP servers

A package can pin stdio MCP servers, each a signed image built on [`deploy/mcp-base`](../../deploy/mcp-base/) (#115). For each one, the launcher:
- checks the image's own signature;
- starts it as `ab-mcp-<id>-<source>` on the sandbox's network, with the sandbox's baseline;
- points its HTTP clients at the egress proxy, except for its own loopback.

The gateway forwards `POST /sandboxes/<id>/mcp/<source>/v1/call` to it. A sandbox whose server stopped is replaced, like one whose proxy stopped, and destroying the sandbox removes its servers.

## The egress proxy

Each sandbox's only way out is **its own Smokescreen** ([`deploy/egress`](../../deploy/egress/), ADR 0010 §6):
- **Exactly the package's hosts**, from its catalog entries. Nothing else, whatever the caller or the code in the sandbox asks for.
- **HTTPS only:** a CONNECT to port 443. Plain HTTP, other ports and chained proxies are refused.
- **Never private, loopback, link-local (so cloud metadata), CGNAT or IPv4-embedding IPv6 addresses**, checked after DNS resolution, and the connection goes to the address that was checked, so an allowed name that resolves (or rebinds) to an internal address is refused. `SANDBOX_EGRESS_DENY_RANGES` adds the platform's own public ranges.
- **It knows which sandbox is asking by where the connection comes from.** It's on that sandbox's network alone (listening only there) and the egress network, where inter-container traffic is off, so there's no credential to leak and nothing shared between tenants.
- **Its log is the egress record:** each decision with the host and the sandbox, tenant and execution IDs, never request contents. It doesn't intercept TLS, so it never sees them.
- **The same baseline:** non-root, read-only, no capabilities, 64 MB of memory, 64 PIDs.

Inside the sandbox, the piece runtime tunnels every TLS connection through it, whatever HTTP library a piece uses.

## The gateway

The worker never shares a network with untrusted code. It calls the gateway, which forwards `POST /sandboxes/<id>/v1/run` and `GET /sandboxes/<id>/healthz` to that sandbox, and nothing else.
- **No secrets, no socket, non-root.** The sandbox's own bearer token passes through, and the sandbox checks it.
- **Unreachable from sandboxes.** It listens only on its control address (`GATEWAY_BIND`, by default the address it has at start, before it joins any sandbox network), so a sandbox can't connect to it.
- **Can't be pointed elsewhere.** It resolves a sandbox's name only on networks the launcher joined it to.

## Running it

`deploy/compose` runs both, from `deploy/sandbox/Dockerfile`, with `runc` and the shared-kernel acceptance, because that's what a laptop has. See [`deploy/compose/README.md`](../../deploy/compose/README.md).
