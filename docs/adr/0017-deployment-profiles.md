# 0017. Deployment profiles: running the platform on Kubernetes

- Status: accepted
- Date: 2026-11-24
- Issue: [#221](https://github.com/Sarathi-Inc/agent-builder/issues/221)

## Context

Today the platform runs only from `deploy/compose`, which is a development stack:
- one machine;
- known passwords;
- root tokens;
- sandboxes on the Docker socket.

The technical guide's phase 13 asks for "enterprise deployment profiles". §15 names three compute profiles:
- **scale-to-zero**;
- **warm pool**;
- **dedicated** (a tenant's own pool, #223).

It also requires that "a profile controls compute, not data isolation". Tenant isolation, per-run sandboxing and authorization apply in every profile.

The project is open source and self-hosted (ADR 0006). Everything here must be open source, and must run on any conformant Kubernetes, not one cloud's.

### What has to change from the compose stack

| Today (compose) | On Kubernetes |
| --- | --- |
| The sandbox launcher holds the Docker socket and makes containers and networks | No node sockets. Sandboxes must be pods: isolation by RuntimeClass and NetworkPolicy |
| One worker process polls every task queue | Run workers and system workers need different scaling, so queues are split by deployment |
| Services hold an OpenBao **root** token | Each service authenticates as itself (its ServiceAccount) and gets only its policy |
| Postgres, Temporal, OpenBao, S3 and Keycloak are containers next to the platform | They're the operator's: external, with their own HA and backups. The chart connects to them |
| Migrations run in a one-off container | A Helm hook Job, before an upgrade's pods start |

### Facts checked on 2026-11-24

- **KEDA's Temporal scaler** (since v2.17, Apache-2.0) scales a Deployment on a task queue's backlog, from and to zero. It has a `targetQueueSize`, and it can count running workflows so as not to scale in under them. Source: [KEDA docs](https://keda.sh/docs/2.21/scalers/temporal/).
- **Agent Sandbox** ([kubernetes-sigs/agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox), a SIG Apps subproject, Apache-2.0) provides:
  - a `Sandbox` resource: one isolated pod, its runtime chosen by RuntimeClass (gVisor or Kata);
  - `SandboxTemplate`, `SandboxClaim` and `SandboxWarmPool`.

  Sources: [the Kubernetes blog, 2026-03-20](https://kubernetes.io/blog/2026/03/20/running-agents-on-kubernetes-with-agent-sandbox), and its [docs](https://agent-sandbox.sigs.k8s.io/docs/).
- **gVisor** runs on Kubernetes as a RuntimeClass (`runsc`) on nodes that have it installed. Managed offerings (GKE Sandbox) provide the same.
- **NetworkPolicy** is only enforced by a CNI that implements it, such as Cilium or Calico. Some clusters accept policies and ignore them.

## Decision

### 1. One Helm chart, three profiles as values files

There's one chart, `deploy/helm/agent-builder`, holding the platform's own components:
- gateway, workers and builder UI;
- model proxy;
- sandbox launcher;
- Tika and ClamAV;
- the migrations Job.

The profiles are values files:

| Profile | Sandboxes | Replicas | For |
| --- | --- | --- | --- |
| `single-tenant.yaml` | Hardened runc, with the launcher's recorded acceptance (`SANDBOX_MULTI_TENANT=0`) | 1 of each; workers scale to zero | One organisation's own install; evaluation |
| `multi-tenant.yaml` | **gVisor required:** the launcher refuses to start without the RuntimeClass, as it refuses today | 1 of each; workers scale to zero | Several tenants on one install |
| `ha.yaml` (on top of either) | as the base profile | 2 or more of every stateless service, PodDisruptionBudgets, spread across zones | Production |

Each profile changes only compute and replicas, never the isolation rules. Multi-tenant is the default.

### 2. External state, connected by values

The chart doesn't run Postgres, Temporal, OpenBao, object storage or Keycloak. It takes, for each:
- an address;
- a Secret, for credentials.

For evaluation only, `values-evaluation.yaml` pulls in open-source subcharts:

| Dependency | Subchart | Licence |
| --- | --- | --- |
| Postgres 18 with pgvector | CloudNativePG | Apache-2.0 |
| Temporal | the official chart | MIT |
| OpenBao | its chart | MPL-2.0 |
| Object storage | SeaweedFS | Apache-2.0 |
| Identity | the Keycloak operator, or any OIDC issuer | Apache-2.0 |

The evaluation install says loudly that it isn't for production. MinIO is not used (AGPL; see ADR 0006).

### 3. Sandboxes on Kubernetes: a launcher backend that makes Agent Sandbox resources

The launcher keeps its interface and its checks:
- the package is verified by digest and signature before anything runs;
- the security baseline;
- the per-run lifetime;
- garbage collection from labels.

It gains a **Kubernetes backend**. For each run it creates, in a dedicated `agent-sandboxes` namespace:
- a **`Sandbox` resource** (Agent Sandbox) for the package image:
  - `runtimeClassName: gvisor`, in multi-tenant;
  - the same baseline as today: non-root, read-only root filesystem, no capabilities, seccomp RuntimeDefault, resource limits, no service-account token, no host namespaces;
- **its egress proxy pod**, Smokescreen, allowing only the package's catalog hosts;
- **NetworkPolicies:**
  - the sandbox may reach only its proxy (and DNS, if the proxy needs it), and only the gateway may reach the sandbox;
  - the proxy may reach the internet but never cluster, private or metadata ranges (`ipBlock` with `except`), on top of Smokescreen's own checks after DNS.

The launcher's ServiceAccount may create and delete only those kinds, only in that namespace. It holds no node socket, no cluster-wide rights, and nothing in the platform's own namespace.

**Warm pools** (the guide's "warm pool" profile) use `SandboxWarmPool`: pre-started, not-yet-assigned sandbox pods for a package version. They're off by default, set per agent in values.

**Self-test before serving.** In multi-tenant mode the launcher starts a probe sandbox at startup and checks that:
- it can't reach the Kubernetes API, the metadata address, the platform's services or the internet except through its proxy;
- its kernel is gVisor's.

If any check fails, the launcher doesn't start. This catches a CNI that silently ignores NetworkPolicy.

### 4. Workers split by queue

The worker process takes `WORKER_QUEUES` to say which of its queues it serves:
- `runs`: the runs queue, `agents-standard` (see the amendment);
- `connections`;
- `knowledge-ingestion`;
- `platform-maintenance`.

The chart runs:

| Deployment | Queues | Scaling (KEDA, Temporal scaler) |
| --- | --- | --- |
| `worker-runs` | the runs queue (runs and builder sessions) | Backlog. Min 1 (see the amendment) |
| `worker-system` | `connections`, `platform-maintenance` | Min 1: a person waits on a sign-in step (#216) |
| `worker-ingestion` | `knowledge-ingestion` | Backlog, min 0 |
| (#223) `worker-pool-<name>` | `agents-standard.<pool>` | One per dedicated pool, its own scaling |

A cold start, from zero to one run worker, costs seconds. The gateway already answers `202` with a handle when a run outlasts its wait. Rolling updates rely on what workflows already do, `workflow.patched` (as in #207 and #200), so a new worker replays old histories.

### 5. Each service authenticates to OpenBao as itself

The root token and the static token variables are replaced by **OpenBao's Kubernetes auth method**. Each service's ServiceAccount maps to a role with only its policies:

| ServiceAccount | Policies |
| --- | --- |
| gateway | `connections-gateway`, `webhooks-gateway`, `payload-codec`, `agent-packages-signer` (it builds and signs packages) |
| worker | `connections-worker`, `webhooks-worker`, `payload-codec` |
| model proxy | `model-providers-read` (**new**: today it uses the root token) |
| launcher | none: it verifies packages with the public key, from a ConfigMap |

`payload-codec` is split out of `connections-worker`, where it lives today, so the gateway can have it without the rest.

The secrets client logs in with the pod's projected token and renews the token before it expires. The compose stack keeps tokens, but the same policies are written there too, so development matches production.

### 6. Everything else

- **Migrations:** a `pre-install` and `pre-upgrade` hook Job, running as the database owner role. App pods use `agent_builder_app` and never hold the owner's credentials. An upgrade fails before any new pod starts if a migration fails.
- **Ingress and TLS:** the chart creates an Ingress or Gateway API route for the gateway and the UI, with an annotations passthrough. TLS comes from the operator's cert-manager or their own Secret. The provider callback (`CONNECTIONS_REDIRECT_URI`) derives from the UI's host.
- **Observability:** an OTLP endpoint value, which the operator's collector receives. Jaeger isn't bundled outside evaluation.
- **Defaults hardened for every pod:**
  - `runAsNonRoot`, read-only root filesystem, dropped capabilities, seccomp RuntimeDefault;
  - resource requests and limits;
  - no automounted token unless the pod uses it;
  - the namespace's Pod Security level set to `restricted`.
- **The piece runtime** (development's shared pieces) isn't deployed. On Kubernetes, pieces run only in each run's sandbox, as in production today.
- **Checked on a real cluster:** CI's chart job runs `helm lint` and `kubeconform` on every profile. A local kind or k3d cluster runs the walkthrough end to end: single-tenant on runc, then multi-tenant on a node with gVisor, with the launcher's self-test passing and then failing with NetworkPolicy off.

## Consequences

- The platform can be installed by someone who isn't us, on their own cluster, with their own state stores.
- The launcher gains a second backend, which is the largest piece of new code. Docker stays for compose. Both share the checks, and the same tests run against both.
- Multi-tenant installs need gVisor nodes and a NetworkPolicy-enforcing CNI. The launcher's self-test refuses the rest, rather than running sandboxes we only believe are isolated.
- Agent Sandbox is young: v1, from March 2026. If it stalls, the backend can make plain Pods with the same RuntimeClass and policies; only warm pools are lost.
- Workers split into three Deployments, which costs a little baseline (one system worker always on) and gives honest scale-to-zero for runs.

## Review questions

Accepted as proposed on 2026-11-24: every question takes the proposed answer.

1. **Sandboxes:** Agent Sandbox `Sandbox` resources (proposed, for warm pools and a maintained controller), or plain Pods the launcher manages itself?
2. **State:** external, with an evaluation-only values file pulling open-source subcharts (proposed), or bundled by default?
3. **Default profile:** multi-tenant (gVisor required) as the chart's default (proposed), or single-tenant, the easier first install?
4. **OpenBao:** Kubernetes auth per ServiceAccount (proposed), or keep static tokens in Secrets for now?
5. **Workers:** three Deployments split by queue (proposed), or one Deployment polling all queues (simpler, no scale-to-zero for runs)?
6. **Issues:** #222, the chart, grows to about 6–7 days with the launcher's Kubernetes backend, the self-test, queue selection and OpenBao Kubernetes auth. I'd split it in four:
   1. the chart, profiles and migrations Job, with external state and the evaluation values;
   2. `WORKER_QUEUES` and KEDA scaling;
   3. OpenBao Kubernetes auth;
   4. the launcher's Kubernetes backend and its self-test, checked on kind or k3d.

   #223 (pools) follows on top of 2.

## Amendment (2026-11-24, #230): run workers keep at least one replica

Running §4 on a cluster showed two things.

**1. The runs queue is `agents-standard` (ADR 0005), not `agent-runs`.** The chart now sets the queue once (`temporal.runsQueue`) and uses it in three places:
- the gateway, as `AGENT_TASK_QUEUE`, where it starts runs;
- the run workers, which poll it;
- KEDA's trigger.

**2. Runs can't scale to zero, as things are.** The gateway reads a run's live state (status, pending approvals, charges) with Temporal **queries**:
- only a running worker answers a query;
- KEDA scales on queue backlog, and a query isn't backlog.

So with no run workers, a run waiting days for an approval could never be read: nothing would ever start a worker to answer.

So:
- **`worker-runs` keeps at least one replica** (two in `ha`) and scales up on backlog. `worker-ingestion` still scales to zero: its status lives in the database. `worker-system` keeps one.
- **When no worker answers within a few seconds**, the gateway says so rather than failing after the RPC's long timeout. A start answers `202` ("started": follow it). A read answers `503` with `Retry-After`, the canonical retryable `unavailable`, on REST, MCP and A2A alike.

True scale-to-zero for runs would need the gateway to read runs from the database rather than by querying the workflow, with the run's state kept current in the runs index. That's a possible follow-up, not part of this phase.

**Update (#239, Phase 14): runs are read from the database.** Each run workflow saves a compact read model when it changes: status, output, error, waiting approvals and waits, usage and times. It's saved in its row of the runs index, encoded as the run's own payloads are (encrypted with its key, offloaded under its tenant if large). The gateway answers reads, results, `wait` and the approvals inbox from it, and writes the first one itself when it admits a run, so a run no worker has picked up yet reads as `running`. Approvals, signals and cancellation still go to the workflow. So `worker-runs` and dedicated pools may scale to zero. The chart keeps one `worker-runs` replica by default only so that starts are quick. Runs started before this change have no saved state, and are still read from their workflow.
