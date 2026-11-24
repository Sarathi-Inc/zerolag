# Agent Builder on Kubernetes

One chart for the platform's own components ([ADR 0017](../../../docs/adr/0017-deployment-profiles.md)):
- gateway, workers and builder UI;
- model proxy;
- Tika and ClamAV, for documents;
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

Packages are pulled by digest from your registry (`sandbox.launcher.imagePullSecret`). Building them at publish time comes with #235. Until then, build them with `agent-package build --push --sign`. Without the launcher, workers run with `PIECE_RUNTIME_URL=none`, and a piece step fails with "no piece runtime configured here". MCP connectors over HTTP and platform actions (memory, knowledge) work either way.

## Workers and scaling

Workers run in three groups (`workers` in values), each a Deployment polling its own queues, scaled by [KEDA](https://keda.sh) (2.17 or later) on the queues' backlog:

| Group | Work | Replicas |
| --- | --- | --- |
| `worker-runs` | Agent runs and builder sessions (`temporal.runsQueue`, `agents-standard`) | At least 1: the gateway reads runs with Temporal queries, which only a running worker answers |
| `worker-system` | Connection sign-ins and revocations, and deletions | At least 1: a person waits on a sign-in step |
| `worker-ingestion` | Documents: scanning, parsing, embedding | Scales to zero |

Install KEDA once per cluster (`helm install keda kedacore/keda -n keda --create-namespace`). With `keda.enabled=false`, each group runs a fixed `max(1, minReplicas)`.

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

   The ServiceAccounts are `<release>-gateway`, `<release>-worker` and `<release>-model-proxy`. Name the roles in `openbao.kubernetes.roles`. `templates/evaluation/state.yaml` shows every step.

   **Alternatively,** `openbao.auth: token` gives every service one token from a Secret. It's simpler, but every service gets every service's policies.
5. **OIDC.** An issuer whose tokens carry an organisation claim and realm roles. `deploy/keycloak/agent-builder-realm.json` is a working Keycloak realm, with clients for the UI, MCP and A2A.
6. **Install:**

   ```bash
   helm install agent-builder deploy/helm/agent-builder -n agent-builder --create-namespace \
     -f deploy/helm/agent-builder/profiles/multi-tenant.yaml -f my-values.yaml
   ```

   `my-values.yaml` sets `publicUrls`, `database.existingSecret`, `objectStorage`, `openbao`, `oidc`, `temporal` and `ingress`. [`ci/external.yaml`](ci/external.yaml) is an example. Without them the chart refuses to render and names what's missing.
7. **Once, a tenant:**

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

Workflows that are already running replay on the new workers. Changes to workflow code are gated by `workflow.patched`, so old histories replay as they ran.

## Checks

`uv run pytest scripts/test_helm.py` needs `helm` and `kubeconform`, and checks that:
- every profile renders, and validates against the Kubernetes schemas (`kubeconform -strict`);
- the pods' hardening holds;
- only the migrations Job sees the owner's DSN;
- the chart's copies of the policies and the realm match the originals.
