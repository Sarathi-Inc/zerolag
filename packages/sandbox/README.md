# agent-sandbox

The sandbox launcher and gateway ([ADR 0010](../../docs/adr/0010-agent-packages-and-sandboxes.md) §3-5, #113). Untrusted code (pieces, and later stdio MCP servers and skill code) runs in **one sandbox per execution**, started from the run's signed agent package.

```
worker ──▶ launcher (Docker socket)      create / get / destroy a run's sandbox
worker ──▶ gateway ──▶ sandbox network ──▶ ab-sbx-<id>:8484   /v1/run, /healthz
```

## The launcher

The only component with the container runtime's socket. For `create(tenant, execution, package@digest)`, it:
1. **Verifies the package:** checks the cosign signature against the configured public key, then opens the package and checks every file against its index. Anything unverified is refused before it's created.
2. **Takes the egress allow-list from the package's own catalog entries**, never from the caller (for the egress proxy, #114).
3. **Pulls by digest** and creates an **internal network for this sandbox alone**: no route out, no published ports, no other sandbox on it. The gateway joins it.
4. **Starts the container with the baseline**, then waits for it to be healthy. The baseline:
   - non-root (`1000:1000`), a read-only root filesystem, every capability dropped, and `no-new-privileges`;
   - the runtime's default seccomp profile, never unconfined;
   - memory with no swap, CPU, PIDs and open files limited;
   - a noexec, size-limited `/tmp`, no mounts, and no logs kept.

**Creation is idempotent per execution.** The same tenant and execution always get the same sandbox, while it runs. It's refused if the package differs. A stopped or crashed sandbox is replaced: it owns no state.

**Destroying removes the container, the network and the gateway's link to it**, then checks all three are gone. `collect()`, every 30 s in the service, destroys:
- sandboxes idle for 10 minutes (so a run waiting days for an approval holds nothing);
- sandboxes past their maximum lifetime (6 hours);
- stopped sandboxes;
- networks left without a sandbox.

All state is in labels, so a restarted launcher carries on.

### The isolation tier

| `SANDBOX_RUNTIME` | | |
| --- | --- | --- |
| `runsc` (default) | gVisor | The multi-tenant default, Linux only. Benchmarked and threat-tested in #116 before we claim it. |
| `runc` | A shared kernel, hardened | Refused in multi-tenant mode unless `SANDBOX_ACCEPT_SHARED_KERNEL=1`, a recorded risk acceptance the launcher logs at start. Development (macOS has no gVisor) and single-tenant installs. |

A runtime that isn't installed is refused at start: the launcher never falls back silently.

## The gateway

The worker never shares a network with untrusted code. It calls the gateway, which forwards `POST /sandboxes/<id>/v1/run` and `GET /sandboxes/<id>/healthz` to that sandbox, and nothing else.
- **No secrets, no socket, non-root.** The sandbox's own bearer token passes through, and the sandbox checks it.
- **Unreachable from sandboxes.** It listens only on its control address (`GATEWAY_BIND`, by default the address it has at start, before it joins any sandbox network), so a sandbox can't connect to it.
- **Can't be pointed elsewhere.** It resolves a sandbox's name only on networks the launcher joined it to.

## Running it

`deploy/compose` runs both, from `deploy/sandbox/Dockerfile`, with `runc` and the shared-kernel acceptance, because that's what a laptop has. See [`deploy/compose/README.md`](../../deploy/compose/README.md).
