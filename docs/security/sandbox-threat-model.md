# Sandbox threat model

What the agent sandboxes defend, against whom, how, and what we test ([ADR 0010](../adr/0010-agent-packages-and-sandboxes.md) §8, #116, acceptance #25). The tier we run and its measured costs are in [`docs/operations/isolation-tier.md`](../operations/isolation-tier.md).

## What runs where

| Code | Trust | Where it runs |
| --- | --- | --- |
| The worker, workflows, the launcher, the gateway | Ours, reviewed | Platform services. Only the launcher has the container runtime's socket |
| Activepieces piece bundles | Third-party npm code, pinned and hash-checked | The run's sandbox, in the piece runtime: a fresh worker thread per call |
| Custom stdio MCP servers | Connector authors' code, signed | The run's sandbox, in its own container, one process per call |
| Smokescreen, our egress wrapper | Open source, pinned; ours | One per sandbox, on its network and the egress network |

**A sandbox is per execution.** It holds one run's package (spec, catalog entries, pieces, the MCP servers it pins) and receives one call's access token at a time. It never sees refresh tokens, OpenBao, the database, other runs, or the platform's credentials.

## Assets

1. **Tenants' connector credentials.** Only the access token for the current call is in a sandbox. Refresh tokens and the vault are out of reach.
2. **Other tenants' data and runs**, and other sandboxes.
3. **The host and the container runtime.** Escaping to them reaches everything.
4. **Platform services and the network they sit on**: the database, Temporal, OpenBao, the worker and the launcher API.
5. **Cloud credentials**, through the metadata service.
6. **Availability**: other sandboxes and the host's capacity.

## Adversaries and entry points

| Adversary | Entry point |
| --- | --- |
| A malicious prompt or document | The model's output and tool inputs. The model only proposes; connector inputs are schema-checked, and writes may need approval (ADR 0005, 0009) |
| A compromised connector response | A provider answering with hostile data or redirects. The data goes back as output, checked against its schema; nothing in it is executed |
| A vulnerable or compromised dependency | A piece, or one of its npm dependencies, or an MCP server's code, running hostile code inside the sandbox |
| A malicious piece update | A new version of a piece. Pieces are pinned by commit and bundle hash, reviewed, and rebuilt from source (ADR 0009) |
| A noisy neighbour | Another run exhausting CPU, memory, processes or disk |

The working assumption for the sandbox is the worst one: **code in it is hostile and has already got past every in-process guard** (the runner's network guard, its TLS guard, its denied modules, Node's permission model).

## Controls, in layers

1. **Inside the runtime.** These controls are not relied on:
   - each call runs in a fresh worker thread;
   - network calls are limited to the catalog's hosts, and certificates are always checked;
   - `child_process` and the other dangerous built-ins are denied;
   - Node's permission model limits file reads to the runtime and the package.
2. **The container baseline** (`agent_sandbox.launcher`):
   - a non-root user (1000), with no capabilities and `no-new-privileges`;
   - a read-only root filesystem, and a 64 MB `/tmp` that is `noexec`;
   - no mounts or runtime sockets, its own PID and IPC namespaces, and no logs kept;
   - limits of 512 MB of memory with no swap, 1 CPU, 128 processes and 1024 open files;
   - the seccomp profile below.
3. **The seccomp profile**: Docker's default, pinned, and tightened (`scripts/seccomp_profile.py`).
   - It denies `ptrace`, `process_vm_readv` and `process_vm_writev`, which the default allows.
   - It drops every rule that needs a capability, so a capability added by mistake still can't reach `mount`, `unshare`, `bpf` and the like.
   - It removes packet and key-management sockets.
4. **The runtime tier.**
   - **gVisor (`runsc`)** puts a user-space kernel between the sandbox and the host kernel. It is registered with `--oci-seccomp`, so the profile above applies inside it too. The launcher refuses runsc without the flag.
   - **Hardened runc** shares the host kernel. In multi-tenant mode it is refused unless a risk acceptance is recorded (ADR 0010 §5).
5. **The network.**
   - Each sandbox's network is internal: it has no route out, and only the gateway and its own proxy are on it.
   - The gateway listens only on its control address.
   - The sandbox's own Smokescreen allows only its package's catalog hosts, over HTTPS. The proxy runs on hardened runc in both tiers, and sandboxes reach it by address.
   - Private, loopback, link-local (and so metadata), CGNAT and IPv4-embedding addresses are refused after DNS resolution.
6. **Verification before anything runs.** The package's signature and contents are checked, and so is each MCP server image's own signature.
7. **Lifecycle.** A sandbox is destroyed when its run ends, after 10 minutes idle, or after 6 hours. Orphaned containers, proxies and networks are collected.

## Threats, controls and tests

`packages/sandbox/tests/test_escape.py` runs its probes in a container with the launcher's exact baseline, on a real sandbox's network. The probes are raw system calls through `ctypes`, made as code that escaped the runtime would make them. Those tests, `test_launcher.py`, and the egress proxy's own tests run in CI on runc and, in the `sandbox-gvisor` job, on gVisor.

| Threat | Controls | Tested by |
| --- | --- | --- |
| Reading or writing host files | Read-only root; mount namespace; masked `/proc`; seccomp | `test_no_way_to_the_host`: writes to `/`, `/etc`, `/proc/sys`, `/proc/sysrq-trigger` and `/sys` are refused; `/proc/kcore`, `/proc/kmsg`, `/dev/mem` and `/dev/kmsg` are unreadable; only the standard devices exist |
| Running written code | `/tmp` is `noexec`; the root is read-only | `exec from /tmp` is refused |
| Mounting, new namespaces, joining namespaces | No `CAP_SYS_ADMIN`; seccomp | `mount`, `unshare` (user, mount and network) and `setns` are refused |
| Debugging or reading other processes | Seccomp (tightened), PID namespace | `ptrace` attach and `process_vm_readv` against its own child are refused (the default profile allows both); fewer than 10 processes are visible |
| Kernel attack surface | Seccomp; no capabilities | `bpf`, `perf_event_open`, `init_module`, `kexec_load`, `keyctl`, `userfaultfd`, `io_uring_setup` and `chroot` are refused |
| Privilege escalation | Non-root; no capabilities; `no-new-privileges` | uid 1000; `CapEff` and `CapPrm` are 0; `NoNewPrivs` is 1; `setuid(0)` is refused |
| Raw and packet sockets (spoofing, sniffing) | No `CAP_NET_RAW`; seccomp drops `AF_PACKET` | Both are refused |
| The container runtime's socket | Never mounted | No `*.sock` in `/run`, `/var/run` or `/tmp` |
| Reaching the internet directly | Internal network: no route, no outside DNS | Connecting by address or by name, and resolving outside names, all fail |
| Cloud metadata, private ranges, platform services | No route; the proxy refuses them after resolving | Direct connections fail; the proxy refuses `169.254.169.254`, `[fd00:ec2::254]`, `127.0.0.1` and another tenant's sandbox (`test_launcher.py`) |
| DNS rebinding | Smokescreen checks the resolved address and connects to it | An allowed name that resolves to a private address is refused (`test_an_allowed_name_that_resolves_to_a_private_address_is_refused`) |
| Hosts outside the allow-list; plain HTTP; other ports | The sandbox's own ACL; HTTPS only (a CONNECT to 443) | Unlisted and sibling hosts, `:80`, `:22`, plain-HTTP proxying and chained proxies are all refused (`test_launcher.py`, `deploy/egress` Go tests) |
| Reaching the gateway or the worker | The gateway listens only on its control address; the worker shares no network | The gateway's port is unreachable from a sandbox |
| Another tenant's sandbox | A network per sandbox | Unreachable directly, and refused by the proxy |
| Fork bomb | 128 processes | Forking stops at the limit (`EAGAIN`); the container survives; the neighbour answers within 2 s |
| Memory exhaustion | 512 MB, no swap | The probe is OOM-killed (137); the neighbour is unaffected |
| Disk fill | Read-only root; a 64 MB `/tmp` | Writing stops at `ENOSPC` within 64 MB |
| Runaway CPU | 1 CPU | Four spinning processes for 6 s; the neighbour's health checks stay under 2 s; `cpu.max` is the configured limit |
| A stale or tampered package, or MCP server image | Signatures and contents verified first | Unsigned, tag-only or tampered packages, and unsigned server images, are refused, and nothing is created (`test_launcher.py`) |
| Leftovers after a crash | State kept in labels; collection with a grace period | Destroy leaves nothing; orphaned networks and proxies are collected; ones still being started are not (`test_launcher.py`) |
| A credential leaking out of the egress proxy | It doesn't intercept TLS; its logs hold only hosts and decisions | The test token never appears in the proxy's log |

## Residual risks

- **A kernel vulnerability, on runc.** Hardened runc still shares the host kernel, and an exploitable kernel bug in an allowed system call is an escape. This is why multi-tenant installs run gVisor, or record a risk acceptance. The isolation tier record says which tier we claim.
- **A gVisor vulnerability.** gVisor reduces the host kernel surface; it doesn't remove it. Keep `runsc` current. MicroVMs (Kata, Firecracker) are the next tier for higher-risk tenants (ADR 0010 §5).
- **Inside a sandbox, code that escapes the runtime can see that run's own secrets:**
  - the current call's access token;
  - the sandbox's token, from `/proc/1/environ`.

  Both are the run's own. The design accepts this: one sandbox per execution, access tokens only, no refresh tokens.
- **An allowed host is still a channel.** Code in the sandbox can send what it holds to any host its connector is allowed to reach, for example by posting data to the tenant's own Slack. The allow-list limits where data can go, not what is sent there.
- **Timing and side channels** between sandboxes on one host are out of scope.
- **Resource fairness is per sandbox, not per tenant.** A tenant with many concurrent runs uses many sandboxes' worth of capacity; admission and rate limits are the gateway's job (phase 6).
- **Network address pools.** Each sandbox uses a Docker network, and Docker's default address pools bound how many can exist on one host. Size `default-address-pools` for the expected concurrency.
