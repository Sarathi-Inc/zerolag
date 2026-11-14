# 0005. Temporal deployment

- Status: proposed
- Date: 2026-11-14
- Phase: [2, Durable execution](https://github.com/Sarathi-Inc/agent-builder/milestone/2)

## Context

The technical guide makes Temporal the only orchestrator ([§5](../architecture/technical-guide-v2.1.md#5-how-one-request-runs), [§9](../architecture/technical-guide-v2.1.md#9-durable-execution-and-task-states)). The V1 default in §3 is "Temporal, preferably managed", and §20 leaves "Temporal or managed Temporal" open until durable execution is implemented. Phase 2 starts that work, so the choice is due now.

Two things about this project shape the answer:

1. **It's open source.** Contributors and self-hosters must be able to run the whole system, tests included, without a paid account or anyone's credentials.
2. **It's also a hosted, multi-tenant service** (§2). The service has to be reliable, upgraded and backed up without a dedicated orchestration team.

The phase 1 engine (#47) already uses Temporal's model: a deterministic graph walk that replays a journal, with every external call behind an executor interface. Phase 2 moves the walk into a workflow and the executors into activities. Where Temporal runs doesn't change that code, as long as we use only the open Temporal SDK APIs.

## Options

| | Temporal Cloud (managed) | Self-hosted Temporal server | Both: SDK-only code, Cloud for the hosted service |
| --- | --- | --- | --- |
| Operating effort | Low: the provider runs the cluster, upgrades and persistence | High: frontend, history, matching and worker services, a persistence database, a visibility store, upgrades and backups | Low for the hosted service; self-hosters choose |
| Open-source friendliness | Poor if required: every contributor needs an account | Good | Good: local dev and CI use a local server, with no account needed |
| Cost model | Consumption-based (actions and storage), no cluster to size | Infrastructure plus people | Cloud costs only for the hosted service |
| Irreversible choices | Few | History shard count is fixed when a cluster is created, so it must be sized up front | Few for us; self-hosters own theirs |
| Lock-in | Low, as long as code avoids Cloud-only APIs | None | Low, by construction |
| Data exposure | Payloads are visible to the provider unless encrypted client-side | Stays in our infrastructure | Mitigated by a payload codec (see below) |

## Decision

**We write against the open Temporal SDK only, and run it in three ways:**

| Where | Temporal | Why |
| --- | --- | --- |
| **Unit and workflow tests (CI)** | The Python SDK's in-process test environment, with time skipping | No external services. Durable timers (waits, approvals, backoff) can be tested in milliseconds. |
| **Local development** | The Temporal CLI dev server (`temporal server start-dev`), optionally through `docker compose` | A single binary, a web UI, no account |
| **Hosted service** (staging and production) | **Temporal Cloud** | Matches the guide's "preferably managed" default, and avoids running a stateful cluster in V1 |
| **Self-hosters** | Any standard Temporal server. We document one reference setup that uses PostgreSQL persistence, matching our own database choice (§12). | Keeps the project fully runnable without Cloud |

### Rules that keep this portable

1. **SDK only.** No Temporal Cloud APIs in application code. The connection (address, namespace, TLS or API-key credentials) comes from configuration alone.
2. **One namespace per environment** (`dev`, `staging`, `prod`), not per tenant. Tenant isolation is enforced by the platform outside Temporal (§12), and a namespace per tenant would multiply operational overhead for no extra guarantee.
3. **Workflow ID = `execution_id`.** Starting a workflow with an ID that is already running is rejected, which backs up the gateway's idempotent admission (#14).
4. **Task queues by runtime class,** for example `agents-standard`. A separate queue is added only for a measured need (§9).
5. **A client-side payload codec encrypts every payload** before it reaches Temporal, with keys from the platform secrets service (§17). Temporal, Cloud or self-hosted, then stores only ciphertext. Large payloads are not put in history at all: they go to object storage and history keeps a reference (§9, acceptance criterion #19).
6. **Search attributes carry identifiers only:** tenant ID, agent ID and version, and status. Never personal data or content.
7. **Pinned versions.** The `temporalio` SDK version is pinned in `uv.lock`, and the dev-server version in the compose file. Upgrades go through a PR with the replay tests below (§20: record the exact release used).

### Determinism safeguards

- The workflow code is the graph walk from `agent_engine`. Clock reads, random tokens, IDs and jitter come from Temporal's deterministic APIs inside workflows, not from the system.
- Model, connector and emit calls, the operation journal and object-storage writes all run as **activities**.
- **Replay tests:** recorded workflow histories from the example specs are replayed against new code in CI, so a non-deterministic change fails before it ships (acceptance criterion #18).

## Open questions for review

1. **Temporal Cloud for the hosted service** (proposed), or self-host from day one to keep all data in our own infrastructure? The payload codec is meant to make Cloud acceptable on data grounds. Is that enough for your first customers?
2. **Region:** which region should the first Cloud namespaces use? It should match the planned database and object-storage region (§12).
3. **Reference self-hosted setup:** document `docker compose` only for now (proposed), or also a Helm chart?

## Consequences

- Contributors need nothing beyond Python, uv and, optionally, the Temporal CLI. CI needs no secrets.
- The hosted service depends on Temporal Cloud's availability and pricing. Leaving stays a configuration change plus a data migration, not a code change.
- The payload codec adds a key-management dependency, and Temporal's web UI then shows ciphertext. Debugging tools must decrypt through an authorised codec endpoint, which is itself audited (§17).
- Self-hosters own their own cluster sizing, including the fixed history shard count. The reference setup documents a sensible default.
- §20 of the technical guide is updated to record this decision once it's accepted.
