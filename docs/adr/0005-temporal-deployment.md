# 0005. Temporal deployment

- Status: proposed
- Date: 2026-11-14
- Phase: [2, Durable execution](https://github.com/Sarathi-Inc/agent-builder/milestone/2)

## Context

The technical guide makes Temporal the only orchestrator ([§5](../architecture/technical-guide-v2.1.md#5-how-one-request-runs), [§9](../architecture/technical-guide-v2.1.md#9-durable-execution-and-task-states)). The V1 default in §3 is "Temporal, preferably managed", and §20 leaves "Temporal or managed Temporal" open until durable execution is implemented. Phase 2 starts that work, so the choice is due now.

**Constraint: Agent Builder is open source, so every dependency must be open source and self-hostable.** Anyone must be able to run the complete system from this repository without a vendor account, a commercial licence or a managed service. The hosted service runs on that same stack. This overrides the guide's "preferably managed" default.

The Temporal server is open source (MIT licence) and self-hostable, so it meets the constraint. The phase 1 engine (#47) already uses Temporal's model: a deterministic graph walk that replays a journal, with every external call behind an executor interface. Phase 2 moves the walk into a workflow and the executors into activities.

## Options

| | Self-hosted Temporal server | Temporal Cloud (managed) |
| --- | --- | --- |
| Licence and availability | Open source (MIT); runs anywhere | Proprietary managed service |
| Meets the open-source constraint | **Yes** | **No:** requires a vendor account and contract |
| Operating effort | We run frontend, history, matching and worker services, plus persistence, visibility, upgrades and backups | The provider runs it |
| Irreversible choices | History shard count is fixed when a cluster is created | Few |
| Data location | Our infrastructure only | Provider's infrastructure |

**Temporal Cloud is rejected** because it fails the open-source, self-hostable constraint. Using it only for the hosted service would also split the system in two: the hosted product would depend on something self-hosters can't run.

## Decision

**We self-host the open-source Temporal server everywhere, and write only against the open-source Temporal SDK.**

| Where | Temporal |
| --- | --- |
| **Unit and workflow tests (CI)** | The Python SDK's in-process test environment, with time skipping. No external services; durable timers (waits, approvals, backoff) can be tested in milliseconds. |
| **Local development** | The Temporal CLI dev server (`temporal server start-dev`), a single open-source binary with a web UI |
| **Reference self-hosted deployment** | `docker compose`: Temporal server services, **PostgreSQL** for persistence and visibility, and the Temporal web UI. All open source. |
| **Hosted service** (staging and production) | The same open-source server, on the managed container platform (§20), with PostgreSQL persistence |

### Why PostgreSQL for Temporal's persistence

- It's already the platform database (§12). One database technology to operate, back up and secure.
- Temporal supports PostgreSQL for both persistence and visibility, so no Cassandra or Elasticsearch is needed in V1.
- Temporal's database is **separate** from the platform's application database: its own instance or cluster, with its own credentials. Orchestration load can't starve tenant queries, and the reverse.
- Backups use PostgreSQL point-in-time recovery, as for the platform database (§12). Restores are part of the release gate (acceptance criterion #39).

### Operating the cluster

1. **History shards are sized at creation and never changed.** The reference setup documents the chosen count, with headroom for the first years of growth. Changing it later means creating a new cluster and migrating.
2. **Each server service (frontend, history, matching, worker) scales on its own.** The compose setup runs them as one process for simplicity; production runs them as separate containers.
3. **Upgrades follow Temporal's supported sequence,** one minor version at a time, schema migration first. Each upgrade is a PR that pins the new server version and passes the replay tests below.
4. **Observability:** the server's Prometheus metrics feed the platform's OpenTelemetry-compatible stack (§17). Task-queue latency and schedule-to-start latency are SLO inputs (§17).
5. **Access:** server endpoints are reachable only from platform workers and the gateway, with mTLS between them. The web UI sits behind platform authentication and is never public.

### Rules that keep this portable and safe

1. **SDK only.** The connection (address, namespace, mTLS certificates) comes from configuration alone.
2. **One namespace per environment** (`dev`, `staging`, `prod`), not per tenant. Tenant isolation is enforced by the platform outside Temporal (§12).
3. **Workflow ID = `execution_id`.** Starting a workflow with an ID that is already running is rejected, which backs up the gateway's idempotent admission (#14).
4. **Task queues by runtime class,** for example `agents-standard`. A separate queue is added only for a measured need (§9).
5. **A client-side payload codec encrypts every payload** before it reaches Temporal, with keys from the platform secrets service (§17). Self-hosting means the data stays on our infrastructure. The codec is still on by default, so database administrators, backups and the web UI never see customer data in plain text. Large payloads go to object storage, and history keeps a reference (§9, #19).
6. **Search attributes carry identifiers only:** tenant ID, agent ID and version, and status. Never personal data or content.
7. **Pinned versions.** The `temporalio` SDK is pinned in `uv.lock`, and the server and dev-server versions in the compose file. Upgrades go through a PR (§20: record the exact release used).

### Determinism safeguards

- The workflow code is the graph walk from `agent_engine`. Clock reads, random tokens, IDs and jitter come from Temporal's deterministic workflow APIs, not from the system.
- Model, connector and emit calls, the operation journal and object-storage writes run as **activities**.
- **Replay tests:** recorded workflow histories from the example specs are replayed against new code in CI, so a non-deterministic change fails before it ships (#18).

## Open questions for review

1. **Production container platform.** §20 says "managed container platform" and §15 says Kubernetes isn't a V1 requirement. Under the open-source constraint, should the reference production setup target plain Docker hosts (with compose or a similar tool), or Kubernetes through Temporal's open-source Helm charts? Proposed: compose first, Helm when a self-hoster or the hosted service needs it.
2. **Shard count.** Proposed: 512 for the hosted service, and 4 for the local and compose setups. It can't be changed later without a migration.
3. **Payload codec key service.** It needs an open-source secrets service. HashiCorp Vault is no longer open source (BSL), so the proposed default is [OpenBao](https://openbao.org/), the open-source fork. Confirm here, or in a separate ADR on secrets.

## Consequences

- The project runs anywhere with no vendor account. Contributors need only Python, uv and, optionally, the Temporal CLI. CI needs no secrets.
- We take on running a stateful Temporal cluster: sizing, upgrades, backups and monitoring. That is real operational work. The reference setup and runbooks become part of the repository.
- The payload codec adds a key-management dependency, and the web UI shows ciphertext unless it's connected to an authorised, audited codec endpoint.
- §3 and §20 of the technical guide are updated to record this decision once it's accepted: "Temporal, self-hosted open-source server".
- The same constraint affects other §20 choices, for example Redis vs Valkey, Vault vs OpenBao, and the connector vendor. Those need their own decisions in a follow-up ADR.
