# Agent Builder on Kubernetes

One chart for the platform's own components ([ADR 0017](../../../docs/adr/0017-deployment-profiles.md)):
- gateway, workers and builder UI;
- model proxy;
- Tika and ClamAV, for documents;
- the renderer, for PDFs ([ADR 0019 §6](../../../docs/adr/0019-files-in-runs.md)): its NetworkPolicy allows it no egress at all, and only workers reach it (pods labelled `agent-builder.dev/renders`). It needs a CNI that enforces NetworkPolicy, like the sandboxes do;
- a migrations Job.

**Your state stays yours.** The chart connects to your Postgres (with pgvector), Temporal, OpenBao, S3-compatible storage and OIDC issuer.

| Profile | File | Sandboxes |
| --- | --- | --- |
| Multi-tenant (default) | `profiles/multi-tenant.yaml` | gVisor, required |
| Single-tenant | `profiles/single-tenant.yaml` | Hardened runc, with the shared kernel accepted ([isolation tier](../../../docs/operations/isolation-tier.md)) |
| High availability | `profiles/ha.yaml`, on top of either | 2–3 replicas, PodDisruptionBudgets, spread across zones |
| Evaluation | `profiles/evaluation.yaml`, with single-tenant | State in the release, known passwords. **Never for production** |

## Sandboxes

Piece connectors (Gmail, Slack, …) and stdio MCP servers run in a sandbox per run: an [Agent Sandbox](https://github.com/kubernetes-sigs/agent-sandbox) (v1.0 or later) pod in the `agent-sandboxes` namespace, under gVisor in multi-tenant mode. Each sandbox has its own egress proxy that allows only its package's hosts. NetworkPolicies let only the sandbox gateway reach a sandbox, and let a sandbox reach only its proxy. Turn it on with `sandbox.launcher.enabled=true` and `sandbox.launcher.packagePublicKey` (the key packages are signed with). The cluster needs:

- **Agent Sandbox** installed (its CRD and controller);
- **a RuntimeClass** named `sandbox.runtimeClassName` (`gvisor`), unless single-tenant with `acceptSharedKernel`;
- **a CNI that enforces NetworkPolicy** (Calico, Cilium, kindnet 0.24+, …).

Before it serves, the launcher runs an isolation self-test: a probe sandbox, made exactly as a run's, must fail to reach the API server, the gateway, the launcher, the metadata address and the internet directly; must reach its own proxy; and must be running on gVisor. If any check fails, the launcher refuses to start, and its log says which check. In multi-tenant mode the self-test always runs.

Every sandbox then starts behind an **isolation gate**: an init container that checks the same targets until isolation is in force, so the package starts only then. Some CNIs let a new pod's first connections through before they apply its policies (kindnet does, for about a second); the gate waits that out, and a sandbox whose isolation never comes fails to start. It adds about a second to a sandbox's start.

### Packages

With sandboxes on, the gateway builds, pushes and signs each published version's package (ADR 0010), and runs start from it, verified by digest. Publishing waits for this (about a second). If it fails, nothing is published, and the gateway answers 503, retryable.

| Value | |
| --- | --- |
| `packages.registry` | Where packages go, as nodes pull from it (`host[:port]`). Required, except in evaluation |
| `packages.base` | The sandbox runtime base, by digest (`host/repo@sha256:…`), in any registry the gateway can read |
| `packages.platform` | The nodes' platform (default `linux/amd64`) |
| `packages.signingKey` | The OpenBao transit key that signs (default `agent-packages`) |
| `packages.existingSecret` | The registry's `username` and `password`, for the gateway and the launcher |
| `sandbox.launcher.imagePullSecret` | For nodes pulling packages: a Secret in the sandboxes namespace |
| `packages.insecure` | Plain HTTP, for a registry without TLS. Never for a real one |
| `sandbox.launcher.packagePublicKey` | The key's PEM, or `openbao` to read it from OpenBao |

The OpenBao roles need, besides those above: the gateway, `agent-packages-signer` and `agent-packages-verify`; with `packagePublicKey: openbao`, a `launcher` role (`openbao.kubernetes.roles.launcher`) with `agent-packages-verify`. Both policies are in `files/openbao/`.

**Evaluation** brings its own registry (zot) when `packages.registry` is empty. Pods reach it by its Service name, `<release>-registry.<namespace>.svc.cluster.local:5000`, and nodes at `localhost:30500` (`evaluation.registryNodePort`). A node's containerd has to be told that the name is there. On kind, before installing:

```bash
R=ab-registry.agent-builder.svc.cluster.local:5000
docker exec agent-builder-control-plane sh -c "
  grep -q config_path /etc/containerd/config.toml || printf '\n[plugins.\"io.containerd.grpc.v1.cri\".registry]\n  config_path = \"/etc/containerd/certs.d\"\n' >> /etc/containerd/config.toml
  mkdir -p /etc/containerd/certs.d/$R
  printf 'server = \"http://$R\"\n\n[host.\"http://localhost:30500\"]\n  capabilities = [\"pull\", \"resolve\"]\n' > /etc/containerd/certs.d/$R/hosts.toml
  systemctl restart containerd"
```

Then push the runtime base there (`kubectl port-forward svc/ab-registry 15000:5000`, `docker push 127.0.0.1:15000/agent-builder/sandbox-runtime:<tag>`), and install with `packages.base=$R/agent-builder/sandbox-runtime@<its digest>`. This works where a NodePort answers on the node's localhost (kube-proxy in iptables mode, as on kind). Elsewhere, use a registry with a real name.

Without the launcher, workers run with `PIECE_RUNTIME_URL=none`, and a piece step fails with "no piece runtime configured here". MCP connectors over HTTP and platform actions (memory, knowledge) work either way.

## Workers and scaling

Workers run in three groups (`workers` in values), each a Deployment polling its own queues, scaled by [KEDA](https://keda.sh) (2.17 or later) on the queues' backlog:

| Group | Work | Replicas |
| --- | --- | --- |
| `worker-runs` | Agent runs and builder sessions (`temporal.runsQueue`, `agents-standard`) | 1 by default, so starts are quick. 0 also works: runs are read from the database (#239), and a run waits for a worker to start |
| `worker-system` | Connection sign-ins and revocations, and deletions | At least 1: a person waits on a sign-in step |
| `worker-ingestion` | Documents: scanning, parsing, embedding | Scales to zero |

Install KEDA once per cluster (`helm install keda kedacore/keda -n keda --create-namespace`). With `keda.enabled=false`, each group runs a fixed `max(1, minReplicas)`.

### Triggers

Agents can start themselves (ADR 0018): an agent's spec declares its triggers, and someone with the `triggers` permission (`owner`, `admin` or `operator`) turns one on, from the agent's page or `POST /v1/agents/{id}/triggers/{name}/enable`. Its runs then run as them. Each trigger that's on is a Temporal Schedule; the `ab-triggers` worker fires it, rechecking its owner and admitting the run as a run started by hand would be. It scales on the `triggers` queue, to zero between firings by default (`triggers.minReplicas`; two in `ha`, so a firing never waits for a pod). The roles that turned a trigger on are trusted for `triggers.authorizationDays` (30), renewed when its owner resumes it. Its OpenBao role, `openbao.kubernetes.roles.triggers`, needs `payload-codec`, and `agent-packages-verify` with sandboxes.

### Dedicated worker pools

A tenant can have workers of its own (ADR 0017 §4). Each pool in `workerPools` is a Deployment, `worker-pool-<name>`, that polls only its own queue, `<temporal.runsQueue>.<name>`, and is scaled on that queue's backlog:

```yaml
workerPools:
  acme: { minReplicas: 1, maxReplicas: 5, targetQueueSize: 5 }
```

An operator then gives the tenant the pool, with the database's owner login:

```bash
platform-db tenant-pool <tenant-id> acme      # its new runs go to the acme pool
platform-db tenant-pool <tenant-id> --shared  # back to the shared workers
```

From then on, the tenant's new runs go only to its pool. They never run on shared workers. While the pool is down, they wait in its queue (reading one shows it as it was last saved), and they run when it's back. Runs that started before a change finish where they began. A pool can scale to zero (`minReplicas: 0`): its runs are read from the database, and KEDA starts a worker when one is queued. Builder sessions stay on the shared workers. A tenant's own admins can't choose a pool: it's an operator's setting, like its plan.

## Install against your own state

1. **Postgres 18 with pgvector.** One database, and two logins:
   - the **owner**: migrations run as it, and only the migrations Job ever sees its DSN;
   - an **app login** that may `SET ROLE agent_builder_app` (ADR 0007).

   Then put both DSNs in a Secret:

   ```bash
   kubectl create secret generic agent-builder-db \
     --from-literal=url='postgresql://app:…@pg.internal:5432/agent_builder' \
     --from-literal=migrationUrl='postgresql://owner:…@pg.internal:5432/agent_builder'
   ```
2. **Temporal.** A namespace with the `AgentTenantId` search attribute:

   ```bash
   temporal operator search-attribute create --namespace agent-builder --name AgentTenantId --type Keyword
   ```
3. **S3.** A bucket (default `agent-payloads`), with its keys in a Secret (`accessKey`, `secretKey`).
4. **OpenBao.** Write the policies in `files/openbao/`, and enable:
   - the `transit` keys `payload-codec` (aes256-gcm96) and `agent-packages` (ecdsa-p256, not exportable);
   - the KV v2 mounts `connections`, `webhooks` and `model-providers`.

   Put the model providers' keys in `model-providers/<provider>`.

   **Each service logs in as itself** (Kubernetes auth, the default: `openbao.auth: kubernetes`), with a short-lived projected ServiceAccount token whose audience is `openbao`. Give OpenBao's own ServiceAccount `system:auth-delegator`, then:

   ```bash
   bao auth enable kubernetes
   bao write auth/kubernetes/config kubernetes_host=https://kubernetes.default.svc
   role() { bao write auth/kubernetes/role/agent-builder-$1 bound_service_account_names=agent-builder-$1 \
              bound_service_account_namespaces=agent-builder audience=openbao token_ttl=1h token_policies=$2; }
   role gateway     connections-gateway,webhooks-gateway,payload-codec
   role worker      connections-worker,webhooks-worker,payload-codec
   role model-proxy model-providers-read
   ```

   The ServiceAccounts are `<release>-gateway`, `<release>-worker` and `<release>-model-proxy`. Name the roles in `openbao.kubernetes.roles`. With `oauthClients.existingSecret`, also `role oauth-clients connections-apps-writer`, for `<release>-oauth-clients`. `templates/evaluation/state.yaml` shows every step.

   **Alternatively,** `openbao.auth: token` gives every service one token from a Secret. It's simpler, but every service gets every service's policies.
5. **OIDC.** An issuer whose tokens carry an organisation claim and realm roles. `deploy/keycloak/agent-builder-realm.json` is a working Keycloak realm, with clients for the UI, MCP and A2A.
   On Keycloak, the sign-in pages can match the UI: mount `deploy/keycloak-themes/studio` at `/opt/keycloak/themes/studio` (CSS and fonts over Keycloak's own login theme, no code) and set the realm's login theme to `studio`. The `evaluation` profile does both.
6. **Install:**

   ```bash
   helm install agent-builder deploy/helm/agent-builder -n agent-builder --create-namespace \
     -f deploy/helm/agent-builder/profiles/multi-tenant.yaml -f my-values.yaml
   ```

   `my-values.yaml` sets `publicUrls`, `database.existingSecret`, `objectStorage`, `openbao`, `oidc`, `temporal` and `ingress`. [`ci/external.yaml`](ci/external.yaml) is an example. Without them the chart refuses to render and names what's missing.
7. **The OAuth clients** people sign in to Google, Slack, GitHub and Notion with, if you offer them: register one per provider, with the redirect URI `<publicUrls.ui>/connections/callback`, put them in a Secret, and set `oauthClients.existingSecret`. A Job stores them in OpenBao on every install and upgrade. [`docs/operations/oauth-clients.md`](../../../docs/operations/oauth-clients.md) has each provider's steps.
8. **Once, a tenant:**

   ```bash
   kubectl -n agent-builder exec deploy/agent-builder-gateway -- platform-db create-tenant Acme
   kubectl -n agent-builder exec deploy/agent-builder-gateway -- platform-db map-identity <tenant> <issuer> <organisation>
   ```

   Label the namespace for Pod Security: `kubectl label ns agent-builder pod-security.kubernetes.io/enforce=restricted`. Every platform pod meets `restricted`.

## Try it on kind (evaluation)

```bash
kind create cluster --name agent-builder --kubeconfig ./kind.kubeconfig
export KUBECONFIG=./kind.kubeconfig            # never your other clusters
docker compose -f deploy/compose/docker-compose.yaml build gateway model-proxy builder-ui piece-runtime
kind load docker-image --name agent-builder agent-builder:local agent-builder-ui:local \
  agent-builder-model-proxy:local agent-builder-piece-runtime:local
helm install ab deploy/helm/agent-builder -n agent-builder --create-namespace \
  -f deploy/helm/agent-builder/profiles/single-tenant.yaml -f deploy/helm/agent-builder/profiles/evaluation.yaml
```

The install prints how to port-forward. Sign in as `alice` / `alice-local-only` at http://127.0.0.1:13000.

**Documents need ClamAV.** It's off in evaluation, because loading its signatures takes about 3 GB of memory. Without it, uploads are accepted and wait (their ingestion workflows are durable). Set `clamav.enabled=true` and they're processed. ClamAV runs as its own unprivileged user: an init container fetches the signatures, `clamd` serves, and a `freshclam` sidecar keeps them current.

## Upgrades

`helm upgrade` runs a new migrations Job, `<release>-migrate-<revision>`. The gateway and workers wait in an init container (`platform-db wait`) until it has applied everything their image expects:
- **A failed migration stops the new pods before they start.** The old ones keep running.
- **Two Jobs at once are safe:** migrate takes an advisory lock.

With `oauthClients.existingSecret`, it also runs `<release>-oauth-clients-<revision>`, which stores the Secret's OAuth clients in OpenBao again: a changed secret takes effect there. Nothing waits for it; sign-ins find the new client as soon as it's stored.

Workflows that are already running replay on the new workers. Changes to workflow code are gated by `workflow.patched`, so old histories replay as they ran.

## Checks

`uv run pytest scripts/test_helm.py` needs `helm` and `kubeconform`, and checks that:
- every profile renders, and validates against the Kubernetes schemas (`kubeconform -strict`);
- the pods' hardening holds;
- only the migrations Job sees the owner's DSN;
- only the OAuth-clients Job mounts the OAuth clients' Secret, and logs in as its own role;
- the chart's copies of the policies and the realm match the originals.
