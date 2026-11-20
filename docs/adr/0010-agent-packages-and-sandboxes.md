# 0010. Agent packages, sandboxes and the isolation tier

- Status: accepted
- Date: 2026-11-18
- Issue: [#111](https://github.com/Sarathi-Inc/agent-builder/issues/111)

## Context

The technical guide (§8, §15, §20) asks for:
- an immutable, **signed OCI image** per agent version, holding the runtime and the version's fixed assets, never customer data or credentials;
- a shared, autoscaled worker pool where **each execution runs in its own sandbox**, with bounded CPU, memory, processes and time;
- hardened containers only where a documented risk assessment accepts a shared kernel, **gVisor** as the preferred V1 candidate, and a microVM as the stronger option later;
- a baseline for every sandbox: non-root, read-only root filesystem, no runtime sockets, seccomp, an allow-listing egress proxy, metadata and private ranges blocked;
- signatures verified before execution (acceptance #36), and escape and egress controls tested against a documented threat model (acceptance #25).

ADR 0006 already chose **cosign** for signing, with keys in OpenBao rather than a public keyless service, and **Syft** and **Trivy** for SBOMs and scanning.

### What runs today, and where the risk is

The engine (our code) interprets a validated spec. A spec can't contain code, so the interpreter is not what needs a sandbox. The code we don't control is:

| Code | Runs today | Shared between |
| --- | --- | --- |
| Activepieces piece bundles (third-party npm code) | The shared piece runtime: a fresh worker thread per call, an in-process egress guard, Node's permission model | All tenants, one process |
| Custom MCP connectors over stdio | **Subprocesses of the worker**, with a minimal environment | The worker host |
| Skill helper code (later, §7) | Not yet | — |
| Document parsing (Tika, ClamAV) | Shared services | All tenants |

Worker threads are not a security boundary: a bug in V8 or in the runtime's guards exposes every tenant's calls in flight. The stdio MCP servers run with the worker's own privileges. Phase 5 closes both gaps.

### Facts checked on 2026-11-18

- **gVisor** (Apache-2.0): `runsc` works as a Docker and containerd runtime and a Kubernetes RuntimeClass. Its default platform is systrap, which needs neither KVM nor ptrace. It runs only on Linux, so not on macOS Docker Desktop's default VM. Users have reported sandbox boot hangs under concurrent starts (releases 20260316 and 20260420). From the end of August 2026, a release ships as several files, and `runsc` won't start a sandbox without them.
- **Kata Containers** and **Firecracker** (Apache-2.0) give a microVM boundary. They need hardware virtualisation (KVM) on the host.
- **Zot** (Apache-2.0) is an OCI-native registry that supports OCI 1.1 referrers, where cosign stores signatures and attestations. Any OCI 1.1 registry works; CNCF Distribution (Apache-2.0) is the alternative.
- **cosign** signs with a key held in OpenBao's transit engine (`openbao://<key>`). The private key never leaves OpenBao.
- **Smokescreen** (Stripe, MIT) is an HTTP CONNECT egress proxy built to stop SSRF:
  - it refuses private and internal addresses after resolving DNS;
  - it applies per-role allow-lists;
  - it is actively maintained (commits up to 2026-11-17).

  Squid is GPL-2.0, allowed as an unmodified service under ADR 0006, but heavier to configure for per-client allow-lists. Envoy (Apache-2.0) can do it, but with far more configuration.

## Decision

### 1. A package is one signed OCI image per agent version

The packager builds the image when a version is published. The base layer is our **sandbox runtime image** (§3), pinned by digest and signed in CI. On top go the version's fixed assets:

| Inside | Never inside |
| --- | --- |
| The published spec, canonical JSON, and its digest | Customer data, documents, memory, run state |
| The catalog entries it uses, at their resolved versions | Credentials, tokens, keys, connection IDs |
| The piece bundles its connectors use, with their `pieces.lock` entries | Tenant or user configuration |
| Its custom stdio MCP servers, if packaged | Anything a run produces |
| Prompts, schemas, and later skill files and static knowledge | |

Each image carries OCI annotations for the agent ID, version and spec digest, plus a Syft SBOM attached as a cosign attestation.

Builds are **reproducible**, as pieces are today: the same inputs give the same image digest. That means deterministic tars with fixed timestamps and owners, sorted entries, and no build-time network beyond the pinned base. Trivy scans each image in CI, and a new critical finding blocks publishing.

### 2. Signing and verification

- **Signing:** cosign signs the image digest with a key in OpenBao transit (`openbao://agent-packages`). Only the publishing service's OpenBao policy may use that key for signing. There's no public keyless service, so self-hosters need nothing outside their own deployment.
- **Storage:** packages live in an OCI registry. The reference setup is **Zot**, and the code uses only the OCI distribution API, so any OCI 1.1 registry works.
- **Verification at execution** (acceptance #36): the launcher pulls by **digest**, never by tag, and checks the cosign signature against the configured public key before anything starts. Inside, the sandbox host still checks every piece bundle's SHA-256 against the package's lock entries, as the piece runtime does today. A failed check fails the run with `connector_error`. It is never skipped.
- **The digest is recorded.** The worker runs the spec from the verified package, so the version that ran is the version that was published. The package digest is stored on the execution and in its trace (§16 of the guide).

### 3. What a sandbox runs

**A sandbox runs untrusted code: pieces, stdio MCP servers and, later, skill helper code.** The interpreter and the Temporal activities stay in the trusted worker. They hold platform credentials (database, OpenBao), which a sandbox must never hold.

- **One sandbox per execution.** It is created lazily, at the run's first call that needs it. All of that run's untrusted calls go to it, and no other run's do. It owns no state: if it's lost, the next call gets a new one and the run continues (§9 of the guide).
- **The sandbox runtime image** is today's piece host (`runtime/piece-runtime`), extended to start the package's stdio MCP servers and talk to them. Its API stays one call in, one result out, authenticated with a per-sandbox token.
- **Credentials still travel per call**, as now (ADR 0009 §5): an access token or API key for that call only. Never a refresh token, never OpenBao access.
- **Inside the sandbox, the current controls stay as a second layer:** a fresh worker thread per call, the in-process egress guard, the TLS guard, denied built-ins, and Node's permission model.
- **The shared piece runtime remains for development and tests**, and for single-tenant installs that choose the hardened-container tier (§5).

### 4. The sandbox launcher

The launcher is a separate service, and **the only component with access to a container runtime**. The worker asks it to:
- **create** a sandbox, idempotent per execution ID: tenant, execution, package digest and the egress allow-list go in; an endpoint and the sandbox's token come back;
- **look one up**;
- **destroy** one.

The launcher:
- verifies the package signature before creating anything;
- applies the baseline (§5) and labels each sandbox with tenant, execution and expiry;
- destroys sandboxes when the run reaches a terminal state, after an **idle timeout** (default 10 minutes, so a run waiting days for an approval holds nothing), and at a **maximum lifetime**;
- **collects orphans** by label at start-up and periodically, and verifies cleanup: the container, its tmpfs, and its proxy allow-list entry are all gone.

It talks to the container runtime through a small backend interface. **Docker Engine comes first**: the compose reference setup and single-host installs. **Kubernetes comes later**: a Pod per sandbox, a RuntimeClass, and a NetworkPolicy. Temporal stays the only source of workflow state; the launcher holds no durable state beyond what it can rebuild from labels.

### 5. Isolation tiers

| Tier | Runtime | Where | Status |
| --- | --- | --- | --- |
| **gVisor** | `runsc` | **Default for multi-tenant deployments** on Linux | V1 target, once §9's benchmark and tests pass |
| **Hardened container** | `runc`, with the baseline below | Development (including macOS), single-tenant installs | Only with a recorded risk acceptance in multi-tenant mode |
| **MicroVM** | Kata Containers with Firecracker or Cloud Hypervisor | Higher-risk tenants or workloads | Later; needs KVM hosts |

The launcher **refuses a shared-kernel tier in multi-tenant mode** unless the deployment sets `accept_shared_kernel: true`, which it logs at start-up. Documentation must not claim gVisor or microVM isolation until that tier passes the threat-model tests (§8).

**The baseline for every tier:**
- a non-root user, a read-only root filesystem, all capabilities dropped, and `no-new-privileges`;
- no host mounts, no runtime sockets, no host network or PID namespaces, and no access to devices;
- a seccomp profile: Docker's default, tightened with our syscall list. gVisor applies its own on top. AppArmor's default profile where the host has it;
- limits on CPU, memory, PIDs and wall-clock time, and a per-sandbox tmpfs with a size quota;
- a network with no route out except the egress proxy (§6), and no DNS except the proxy's.

### 6. Network egress through one allow-listing proxy

- **Smokescreen** runs as a separate container. Sandboxes sit on an internal network whose only route out is the proxy, so a piece that ignores the in-process guard still can't get out.
- **The allow-list is the run's.** Each sandbox may reach exactly the egress hosts of its agent's catalog entries, which the launcher sets when it creates the sandbox. The proxy identifies the sandbox by where the connection comes from (question 3, as settled in #114), never by anything the sandbox's code chooses.
- **Always refused:** private ranges, loopback, link-local, cloud metadata addresses (169.254.169.254, fd00:ec2::254), and the platform's own services. The check runs **after DNS resolution**, and the connection goes to the address that was checked, so DNS rebinding can't swap it.
- **HTTPS only**, via CONNECT. The proxy doesn't intercept TLS, so it never sees credentials or payloads.
- **Denials are logged** with sandbox, tenant and execution IDs and the host, never the request.

### 7. The worker's side

- The connector activity asks the launcher for the run's sandbox, then calls the host inside it. Retries, outcome rules and error mapping are unchanged (ADR 0009 §6): a sandbox that disappears mid-call is a failure after possibly sending, so a write's outcome is unknown.
- **stdio MCP servers move into the sandbox.** HTTP MCP servers stay where the operator runs them, reached directly from the worker as now, because they are operator infrastructure, not third-party code in our process.
  - *Settled in #115:* each stdio server ships as **its own image**, built on `deploy/mcp-base`, signed with the package key, and **pinned by digest in the agent's package**, so the package signature covers which server code runs. The launcher also checks the image's own signature. It runs the image in the run's sandbox with the same baseline and egress proxy. The image's entrypoint, the MCP host (`packages/mcp-host`), starts the server once per call with the call's credential. The server contract is unchanged.
  - *Rejected alternative:* putting each server's code and interpreter into the agent package itself, because every package base would then carry every language's runtime.
- The workflow destroys the sandbox in a final activity when the run ends, and the launcher's idle timeout and garbage collection cover the rest.

### 8. Threat model

`docs/security/sandbox-threat-model.md` names the assets, adversaries, entry points, controls and residual risks. At least it covers:
- malicious prompts and documents;
- vulnerable or compromised dependencies, including a malicious piece update (stopped by pinning, review and hashes);
- compromised connector responses;
- sandbox escape;
- noisy neighbours exhausting CPU, memory, processes or disk;
- reaching cloud metadata, private ranges or platform services.

**Tests run from inside a sandbox, on every tier we claim** (acceptance #25):
- **Host access:** reading host files, `/proc` and `/sys` leaks, mounting, `ptrace`, raw and packet sockets, privilege escalation (setuid, capabilities), and the container runtime socket.
- **Network:** metadata addresses and private ranges, directly and through the proxy; DNS rebinding; hosts outside the allow-list; plain HTTP.
- **Resources:** fork bombs, memory exhaustion, disk fill, and runaway CPU. The sandbox is stopped, and other sandboxes are unaffected.
- **Tenancy:** one sandbox can't reach another, or another run's data.
- **Cleanup:** after destroy and after a launcher crash, nothing is left behind.

### 9. Choosing the tier: the benchmark

Before the release gate records the tier, measure hardened `runc` against `runsc`:
- cold start (p50 and p95) and concurrent starts, given the reported gVisor boot hangs;
- warm call latency;
- memory per sandbox;
- calls per second;
- compatibility: every piece's conformance suite and the MCP tests pass under `runsc`.

The results and the decision go in `docs/operations/isolation-tier.md` with the residual risks. *Recorded in #116:* gVisor, registered with `--oci-seccomp`, is the multi-tenant tier. A cold start costs +0.8 s and a sandbox +20 MB, and every compatibility test passes. The egress proxy runs on hardened runc in both tiers. If gVisor fails compatibility or its overhead is unacceptable, the fallback is the hardened tier for single-tenant installs only, while microVMs are evaluated. It is never a silent downgrade.

## Resolved review questions

Accepted by the maintainer on 2026-11-18, with the proposed answers:

1. **What a sandbox runs:** untrusted code only (pieces, stdio MCP servers, later skill code), with the engine in the trusted worker. *Alternative:* run each execution's activities inside the sandbox. That would put platform credentials in it, so not proposed.
2. **Default tier:** gVisor for multi-tenant deployments, subject to §9. Hardened containers for development and single-tenant installs, or with a recorded risk acceptance. MicroVMs later.
3. **Egress proxy:** Smokescreen, unmodified. Per-sandbox identity is a short-lived TLS client certificate or a proxy credential the launcher issues; which one gets settled in #114. *Alternative:* a small proxy of our own. That means less configuration, but security-critical code we'd maintain.
   - **Settled in #114: neither. Each sandbox gets its own proxy.** Unmodified Smokescreen identifies clients only by a client certificate's common name, and can't reload its ACL. One shared proxy would need a restart for every sandbox created, which drops every open tunnel, or our own code to reload it.
   - Instead the launcher starts **one Smokescreen per sandbox** (`ab-egr-<id>`, about 13 MB on disk and a few MB of memory). It joins only that sandbox's network and the egress network, the one network with a route out, which has inter-container traffic off. It listens only on the sandbox's network.
   - So **the sandbox is identified by where its connection comes from**: there's no certificate or credential that code in the sandbox could leak, and nothing that's shared between tenants. The proxy's ACL is fixed for its life and removed with it.
   - Smokescreen is used **as a library, the way its README describes, not forked** (`deploy/egress`, about 200 lines of Go, with tests). The wrapper:
     - writes the sandbox's ACL;
     - turns off the `open` and `report` policies;
     - adds **HTTPS only**: a CONNECT to port 443, which Smokescreen can't express;
     - refuses client-chosen upstream proxies;
     - puts the sandbox, tenant and execution IDs on every log line.
4. **Registry:** Zot in the reference setup, any OCI 1.1 registry supported.
5. **Backends:** Docker Engine first, Kubernetes later in phase 5 or 8.
6. **Sandbox granularity:** one per execution, created lazily, with an idle timeout. *Alternatives:* one per call is slower, and one per tenant shares a sandbox across runs.

## Implementation

| Issue | Scope |
| --- | --- |
| [#112](https://github.com/Sarathi-Inc/agent-builder/issues/112) | Packages: reproducible OCI images, SBOM, cosign with OpenBao transit, Zot (acceptance #36) |
| [#113](https://github.com/Sarathi-Inc/agent-builder/issues/113) | The sandbox launcher: lifecycle, baseline, tiers, the Docker backend |
| [#114](https://github.com/Sarathi-Inc/agent-builder/issues/114) | The egress proxy: per-sandbox allow-lists, refused ranges, rebinding |
| [#115](https://github.com/Sarathi-Inc/agent-builder/issues/115) | The worker runs pieces and stdio MCP servers in the run's sandbox, from the verified package |
| [#116](https://github.com/Sarathi-Inc/agent-builder/issues/116) | The threat model, escape and egress tests, the benchmark, and the recorded tier (acceptance #25) |

## Consequences

- Third-party and custom connector code no longer shares a process with other tenants' calls, or a host with the worker's credentials.
- Every run is tied to a signed, reproducible package digest, so what ran can be proven and rebuilt.
- More moving parts: a registry, a launcher, a proxy, and a container runtime that the launcher must control. The launcher is privileged and becomes a high-value target. It stays small, holds no platform secrets, and does nothing but sandbox lifecycle.
- The first call in a run pays the sandbox cold start. The idle timeout trades that against holding resources. Warm pools (§15 of the guide) can come later.
- gVisor is Linux-only. Development on macOS uses the hardened tier, so multi-tenant isolation can only be verified on Linux CI and hosts.
- Residual risks stay documented: gVisor or kernel bugs, proxy bugs, side channels between sandboxes on one host, and the launcher itself.
