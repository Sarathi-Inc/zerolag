# Chat-to-agent builder: visual technical guide (V2.1)

Nov 13, 2026 · @Chitta

## 1. At a glance

The platform turns a chat instruction into a working agent that other apps and agents can call through REST, MCP or A2A.

&#91;embedded content: big picture · chat to spec to package to callable agent\]

The builder writes a spec, not application code. The spec is tested, then packaged as an immutable artifact. After publishing, the agent runs without the builder.

Five ideas carry the whole design:

- **Spec is the source of truth.** It fixes behaviour, permissions and limits for each version.
- **Packages never hold data or secrets.** Customer data, credentials and run state live in platform services.
- **Every run is durable.** It has a saved identity, state, checkpoints and a final outcome.
- **Tenant boundaries are enforced outside the model.** A prompt is never an authorization mechanism.
- **Usage is metered centrally.** Every billable event traces to a tenant, caller, agent version and run.

This guide is a visual companion to the V2.1 specification (status: proposed V1 architecture). Where they differ, the specification governs.

## 2. Scope of V1

V1 is a hosted, multi-tenant product with pre-built connectors. Self-hosting, visual editing and code generation are left out.

| In V1 | Not in V1 |
| --- | --- |
| Chat builder that writes a versioned agent spec | Generating new connectors from chat |
| Pre-built integrations, tenant-scoped memory and knowledge (RAG) | Visual drag-and-drop workflow editor |
| Immutable, independently versioned agent packages | Screen or browser control (agents use approved APIs only) |
| Shared, autoscaled execution with isolated per-run sandboxes | Arbitrary code generation or package installs from prompts |
| Durable execution for short and long tasks | Multi-agent teams inside one package |
| REST API first, then MCP and A2A adapters | Customer-managed, self-hosted or offline deployments |
| Authentication, authorization, metering, credit reservations, limits | A dedicated graph-memory service (unless a validated use case needs it) |
| Testing, publishing, versioning, rollback and execution traces |  |

External agent-to-agent calls are still possible through the supported protocols, subject to authorization.

## 3. Design principles and V1 defaults

Twelve principles shape every later section.

1. **The builder writes a spec, not application code.** The spec is the source of truth.
2. **The builder is not needed at run time.** Agents run from immutable packages.
3. **Packages are portable; runtime state is external.** No data, credentials or memory inside.
4. **The execution contract is versioned.** Schemas, capabilities and limits are fixed per version.
5. **Connectors are pre-built and capability-scoped.** The builder selects; it cannot invent.
6. **No publish without verification.** Schema, security, connector, workflow and behaviour tests must pass.
7. **Execution is durable.** Every run has a saved identity, state, checkpoint and outcome.
8. **Side effects are idempotent where possible.** Retries must not casually repeat external actions.
9. **Tenant boundaries are enforced outside the model.**
10. **Usage is accounted for centrally.**
11. **Execution scales independently** from control and data services.
12. **Changes are versioned and reversible.**

### V1 default decisions

These are product assumptions chosen so implementation can start. They are not facts fixed by the original document.

| Decision | V1 default | Later option |
| --- | --- | --- |
| Hosting model | Multi-tenant hosted SaaS | Customer-managed or self-hosted |
| Agent reuse | One immutable version serves many tenants | Dedicated deployment for enterprise isolation |
| Agent runtime | Isolated execution containers from an autoscaled worker pool | Dedicated worker pools or containers |
| Workflow orchestration | Self-hosted open-source Temporal server, PostgreSQL persistence ([ADR 0005](../adr/0005-temporal-deployment.md)) | Another durable orchestrator behind an internal interface |
| Primary database | Managed PostgreSQL with tenant isolation and Row-Level Security | Sharded PostgreSQL when load justifies it |
| Vector search | pgvector | Dedicated vector service when scale demands it |
| Object storage | S3-compatible API; SeaweedFS in the reference setup ([ADR 0006](../adr/0006-open-source-dependencies.md)) | Customer-managed storage for self-hosting |
| Cache and coordination | Valkey ([ADR 0006](../adr/0006-open-source-dependencies.md)) | Another open-source, RESP-compatible store |
| Connector authorization | Platform connection service and OpenBao token vault ([ADR 0006](../adr/0006-open-source-dependencies.md)) | — |
| Model access | Shared model proxy with per-tenant and per-run budgets | Customer-provided model credentials for exported deployments |
| Package export | Not a V1 requirement | Licensed export or self-hosting |
| Long-running jobs | Durable task execution | Advanced event-driven workflows |

Execution workers can scale to zero when idle. The gateway, orchestrator, database, storage, secrets and observability still carry a baseline cost.

## 4. System architecture: four planes

The platform has four logical planes. V1 may deploy them as fewer services; the boundaries matter more than the number of deployables.

&#91;embedded content: system map · 4 planes, 19 components\]

Only the agent sandboxes scale with demand and can drop to zero. Everything else is a shared service that stays up.

| Component | Availability model |
| --- | --- |
| Builder | Build time only; scales independently |
| Spec and package registry | Shared platform service |
| Gateway | Highly available shared service |
| Credit and usage service | Highly available shared service |
| Model proxy | Horizontally scalable shared service |
| Connection service | Highly available shared service |
| Workflow orchestrator | Durable shared service |
| Worker pool (sandboxes) | Autoscaled; may scale to zero |
| Data services | Managed persistent services |
| Observability | Shared platform service |

## 5. How one request runs

Every call takes the same eight-step path, whichever protocol it arrives on.

&#91;embedded content: request path · 8 steps\]

Three points to hold on to:

- **The gateway decides who you are.** Tenant IDs, connection IDs, roles or budget overrides in the request body are not trusted.
- **Temporal is the only orchestrator.** Its task queues schedule the work. V1 adds no second general-purpose queue.
- **The sandbox gets a limited pass, not the keys.** It receives a signed, short-lived context and never holds unrestricted platform credentials.

If a run may outlast the synchronous time budget, the caller gets an accepted task ID instead of waiting on an open connection.

## 6. Agent spec and workflow graph

The agent spec is one versioned JSON or YAML document. The builder writes it, the runtime reads it, and the protocol adapters derive their schemas from it.

### The workflow is a bounded graph

V1 workflows are directed acyclic graphs. Loops exist only as explicit bounded `foreach` nodes; cycles are not allowed in a published graph.

&#91;embedded content: illustrative workflow fragment · 11 nodes, 2 decisions\]

This picture follows the illustrative fragment in the specification. The fragment does not say what follows Execute action. For financial, compliance, permission or other high-impact decisions, deterministic code or an authorized human makes the final call. A model may extract or explain, but it is never the sole authority.

### Two execution classes

| Class | Meaning | Used for |
| --- | --- | --- |
| `deterministic` | Fixed program logic. Same inputs and same external responses give the same decision path. | Validation, arithmetic, policy checks, routing, schema mapping |
| `model_assisted` | A model does a bounded task and returns schema-constrained output. Output can vary. | Extraction, classification, drafting, summarization, research |

A model step is not deterministic just because it sits at a fixed place in the graph.

### Node types

| Node | Purpose | Key constraint |
| --- | --- | --- |
| `start` | Entry point | Exactly one per workflow |
| `end` | Terminal output | At least one reachable |
| `transform` | Deterministic mapping or validation | No arbitrary code |
| `model` | Constrained model task | Pinned model policy, bounded output, schema |
| `connector` | Call an approved connector action | Capability scope, timeout, idempotency policy for writes |
| `condition` | Branch on validated data | Deterministic, allowlisted expression language |
| `parallel` | Run independent branches | Explicit concurrency limit and join policy |
| `foreach` | Iterate over a collection | Maximum item count and per-item budget |
| `approval` | Pause for a human decision | Bound to an immutable action payload hash |
| `wait` | Wait for a signal or event | Deadline and timeout transition |
| `emit` | Publish a result or event | Destination and data policy declared |

Every node declares a stable ID and type, input mapping and output schema, success and failure edges, timeout and retry policy, maximum attempts and output size, required permissions, and whether it can cause external side effects.

### Dataflow and control rules

- **Data references** are statically resolvable and type-checked at publish time.
- **Outputs** are node-scoped. One node cannot overwrite another node's output.
- **Branches** get the same immutable upstream snapshot; only the selected branch runs.
- **Parallel joins** support `all_success`, `any_success` and `best_effort`. `fail_fast` is a failure policy that cancels outstanding branches.
- **`foreach`** needs a maximum item count, concurrency and aggregate budget. Each item has its own scope and a stable key.
- **Failures** are distinct outcomes: retry exhaustion, timeout, cancellation and non-retryable error.
- **Cancellation** reaches child branches where supported. Completed external side effects are not undone.
- **Signals and approvals** are tied to execution ID, node ID, expected state and an unguessable token. Duplicate or stale signals are rejected.

V1 uses an explicit join contract on `parallel`: branches are nested sub-graphs owned by the node, and there is no dedicated `join` node. See [ADR 0002](../adr/0002-parallel-join-representation.md).

### Top-level fields

| Field | Purpose | Changes at run time? |
| --- | --- | --- |
| `schema_version` | Version of the spec schema | No |
| `id`, `version` | Stable identity and immutable version | No |
| `metadata` | Name, description, tags, owner | No |
| `contract.input`, `contract.output` | JSON Schemas for caller input and final result | No |
| `workflow` | Bounded directed workflow graph | No |
| `models` | Exact provider and model configuration | No; secrets stay external |
| `connectors` | Connector IDs, permitted actions, scopes | No; the connection is bound at run time |
| `memory` | Permitted categories, retention, retrieval policy | Policy no; records yes |
| `knowledge` | Source references and retrieval configuration | Config no; source data and index versions under controlled policy |
| `permissions` | Tool, data and side-effect permissions | No |
| `limits` | Run, step, token, time, spend, concurrency limits | Upper bounds fixed; plan limits may be stricter |
| `retry_policies` | Retryable error classes, attempts, backoff | No |
| `approvals` | Actions needing human approval and payload rules | No |
| `tests` | Functional, negative, security and connector-call tests | No, per release |
| `deploy` | Runtime class and availability profile | Separately versioned deployment setting |
| `skills_used` | Skill IDs, versions, content hashes | No |
| `artifacts` | References and digests for package, prompts, schemas | No |

### Four validation stages

1. **Structural:** JSON Schema, required fields, valid references, allowed node types.
2. **Semantic:** reachability, no unbounded loops, compatible types, bounded concurrency, valid error paths and retry policies.
3. **Security:** declared connector actions, tenant-scoped data access, least-privilege scopes, no embedded secrets, approved skill hashes.
4. **Operational:** spend, token, time, payload and concurrency limits are present and consistent.

An invalid spec cannot be packaged or published.

## 7. Builder and skills

The builder turns chat into a valid, tested spec. It runs only at build time and works as nine small roles, not one unconstrained prompt.

&#91;embedded content: builder pipeline · 9 roles, 1 repair loop\]

The repair loop stops after a configured number of attempts. On repeated failure the builder shows the failing requirement and asks the user. It must never quietly weaken permissions or tests to make a spec pass. Builder runs are metered, with their own budget and rate limits.

### Skills

A skill is a versioned package of written know-how and, where needed, reviewed helper code. Skills use the open `SKILL.md` format where suitable and can be used at build time or by an agent step at run time.

| Kind | Covers | Example |
| --- | --- | --- |
| Connector skill | Limits, payload formats, pagination, rate limits, common errors | Gmail: message and thread identifiers, rate limits |
| Pattern skill | Reviewed patterns for one agent type | Retrieval agent, approval workflow, long-running task |
| Spec skill | How to produce one part of the spec | Prompt, schema or test generation |
| Runtime helper | Small reviewed library for a deterministic operation | Date normalization, document metadata extraction |

Skill rules in short:

- Trusted platform rules load skills. The model does not pick them freely.
- Every skill has a version, immutable content hash, owner and review status.
- Executable skills have pinned dependencies, static analysis, vulnerability scanning and an SBOM.
- Skill code runs sandboxed with least-privilege file and network access, and cannot read secrets directly.
- The spec records skill IDs, versions and hashes; the registry verifies the hashes before execution.
- Updating a skill creates a new skill version and a new agent package. Nothing published is edited in place.
- Community skills are not installed without review.
- Documents, connector data and user content are data, never trusted instructions.

## 8. Agent package and runtime isolation

The package is an immutable, signed OCI image. It holds the runtime and the fixed assets of one agent version, and nothing that belongs to a customer.

&#91;embedded content: package contents · 8 things inside, 6 never inside\]

### How a package runs

V1 uses a shared autoscaled worker pool. Each execution runs in its own sandbox with a separate filesystem namespace and bounded CPU, memory, process count and wall-clock time. One package version can serve many tenants; each run gets its own trusted execution context. A few warm workers may be kept for speed, but there is no need for one always-on container per agent.

### Isolation tiers

A container shares the host kernel, so it is not equal to a virtual-machine boundary.

| Option | Position in the spec |
| --- | --- |
| Hardened containers | Acceptable only where the documented risk assessment accepts the shared-kernel boundary and extra controls are in place |
| gVisor | Preferred V1 candidate to evaluate, subject to compatibility and performance testing |
| Firecracker or another microVM | Stronger option for higher-risk tenants, workloads or enterprise tiers |

The V1 release gate must record the chosen technology and the residual risks. gVisor or microVM support must not be claimed until it is built and tested.

Before multi-tenant production, the threat model must cover malicious prompts and documents, vulnerable dependencies, compromised connector responses, sandbox escape, noisy-neighbour resource exhaustion, and attempts to reach platform metadata or internal services.

### Security baseline for every sandbox

- Non-root user, read-only root filesystem, no privileged mode, no host or container-runtime sockets.
- CPU, memory, process and time limits; per-run temporary storage with quotas and verified cleanup.
- Seccomp and AppArmor (or equivalent) profiles with an explicit syscall policy.
- Network egress only through an allowlisting proxy. Cloud metadata endpoints, private ranges and control-plane endpoints are blocked unless explicitly required.
- DNS-rebinding-resistant destination checks and SSRF protection on every URL-fetching capability.
- No direct access to the platform database or secrets vault except through scoped service credentials.
- Signed package verification before execution, and runtime policy enforcement on connector and model calls.

A dedicated worker pool for enterprise tenants can come later. It changes the isolation tier, not the agent contract.

## 9. Durable execution and task states

The engine reads the spec and walks the workflow graph. It never compiles model-generated code, and a worker crash never loses a task.

&#91;embedded content: task states · 6 non-terminal, 5 terminal\]

The orchestrator validates every transition. A new attempt after a terminal failure is a new execution or an explicitly authorized retry.

### Lifecycle of one run

1. Receive a trusted execution envelope from the orchestrator.
2. Validate input against `contract.input`.
3. Resolve tenant, user, caller, agent version and connections from trusted context.
4. Load run state and permitted memory and knowledge references.
5. Execute graph nodes within node permissions, step budgets and global limits.
6. Save a checkpoint after each node and before and after any external side effect.
7. Validate the final result against `contract.output`.
8. Save the terminal result and trace metadata.
9. Emit usage events and settle the reserved budget.

### Who owns what: Temporal and the sandbox

| Temporal | Sandbox launcher and sandboxes |
| --- | --- |
| Owns durable workflow state, timers, signals, retries and workflow-level cancellation | Launcher provisions, starts, monitors and destroys sandboxes |
| Task queues schedule workflow and activity workers | Sandboxes run agent code and return compact status and result references |
| Workflow code is deterministic; external I/O and side effects run in activities | Sandboxes do not own durable state; one can be replaced without losing the run |
| History carries compact metadata and references | Large documents, transcripts and outputs go to object storage |

A separate queue may be added only for a specific measured need. It must never compete with Temporal as the source of workflow state.

### Durability rules

- Every run has a globally unique `execution_id` and a stable `idempotency_key`.
- State and checkpoints are saved outside the worker container; after a crash the orchestrator reschedules from the last safe checkpoint.
- Long waits use durable timers and signals, not a worker sleeping while holding resources.
- A client disconnect does not cancel a task unless the request asked for that.
- Deadlines are absolute and saved.
- Retries use bounded attempts, exponential backoff with jitter and error classification. Non-retryable errors fail immediately.
- Failed tasks can go to a dead-letter or operator-review state for diagnosis.

## 10. Safe external writes and human approval

Third-party APIs offer no universal exactly-once guarantee. The platform therefore aims for at-least-once delivery with idempotent operations, and keeps a durable journal of every connector write.

&#91;embedded content: connector operation journal · 7 states\]

If a worker crashes after the provider accepted a request but before the response was saved, the operation is `uncertain`, not `failed`. Reconciliation then decides whether a retry is safe. Where the provider offers neither idempotency nor a reliable lookup, the operation goes to `manual_review`.

| Status | Meaning |
| --- | --- |
| `prepared` | Intended action and canonical payload are durably recorded before dispatch |
| `submitted` | Dispatch has begun; the provider may have received it |
| `confirmed` | Provider success and its reference or result are durably recorded |
| `uncertain` | The outcome cannot be determined from the response path |
| `reconciling` | A provider lookup or other reconciliation is in progress |
| `failed` | The provider definitively rejected the action, or a non-retryable failure occurred |
| `manual_review` | No safe automated reconciliation; an operator or user must decide |

Each journal record is keyed by a stable `operation_id`. It holds at least the tenant, execution, node and connection IDs, the connector and action version, idempotency key, canonical request hash, status, provider reference, response reference, attempt count and timestamps.

### Rules for every connector write

- The catalog declares whether the provider supports idempotency keys.
- The runtime derives a stable idempotency key from execution ID, node ID and logical operation ID.
- Intent and provider result are saved before the node is marked complete.
- A retry first inspects the journal, then follows the provider's idempotency or reconciliation procedure.
- A changed request hash is a new logical operation. It cannot reuse the earlier approval or idempotency key.
- If a safe retry cannot be guaranteed, the action is non-retryable or needs human reconciliation.
- Compensating actions are separate best-effort actions, not a database rollback.

### Human approval

An approval is permission for one exact action, not a general upgrade of the agent's permissions. It binds to:

- Tenant and user context
- Agent ID and immutable version
- Execution ID and node ID
- The exact action and connector target
- The canonical action payload and its cryptographic hash
- Expiry time and allowed approver roles

Any change to the approved payload cancels the approval and needs a new one.

## 11. Connectors and authorization

Connectors are hand-built, reviewed and tested. The builder only picks connectors and actions from a catalog.

&#91;embedded content: credential brokering · 4 steps\]

### Token handling

- Each connection belongs to a tenant and, where it applies, a user.
- The gateway injects the authenticated tenant and principal. Identifiers typed into user input carry no authority.
- Tokens never appear in prompts, traces, model context or logs.
- OAuth refreshes are serialized per connection to avoid refresh-token rotation races.
- Scopes follow least privilege. A write scope is not granted just because the connector supports writes.
- Revoked, expired or disconnected accounts fail with a normalized authorization error and a path to reauthorize.

### What each catalog action declares

- Connector ID, action ID and version
- Input and output schemas
- Authentication method and required OAuth scopes
- Read or write classification and data sensitivity
- Rate limits and retryable error classes
- Timeout and pagination behaviour
- Idempotency support and reconciliation strategy
- Whether human approval is required
- Error normalization rules

### Reliability and vendor strategy

Every connector implements one common internal interface: authentication, token refresh, request validation, rate-limit handling, pagination, retries, idempotency, cancellation, error normalization, health checks and audit events. Retries are connector-specific, use bounded exponential backoff, and never repeat permanent authorization or validation failures.

Behind that interface, tool integrations come from open-source Activepieces pieces, and additional requirements are met with custom MCP connectors ([ADR 0006](../adr/0006-open-source-dependencies.md)). Nango, Composio and Arcade were evaluated and rejected under the open-source, self-hostable constraint. No framework may leak into the agent spec.

## 12. Data, memory and knowledge

Run state, memory and knowledge are three separate stores, and none of them lives in the agent package.

| Store | Holds | V1 implementation | Note |
| --- | --- | --- | --- |
| Workflow state | Task history, node progress, timers, signals, retry state | Temporal workflow history | Authoritative orchestration state |
| Run metadata | Searchable execution records, ownership, status, result references | PostgreSQL | Tenant-scoped read model, reconciled from orchestration events |
| Memory | Small approved facts and user or tenant preferences | PostgreSQL | No raw transcript by default |
| Knowledge metadata | Source IDs, ACLs, versions, ingestion status, index references | PostgreSQL | Permission metadata is authoritative |
| Knowledge files | Original documents and derived artifacts | Object storage | Encryption, lifecycle and deletion policies |
| Vector index | Embeddings and chunk references | pgvector | Metadata filters and permission checks required |
| Cache and coordination | Cached retrieval, rate counters, short-lived locks | Redis | Never the only copy of durable state |

SQLite is fine for local development and tests. It is not the hosted production store.

### Tenant isolation

Every durable record carries a tenant ID and, where needed, user, agent and connection IDs. PostgreSQL Row-Level Security is on for tenant-owned tables, and application services also enforce authorization. RLS is defence in depth, not the only check. Tenant and principal values come from signed platform context, never from model output or caller-controlled fields. Cross-tenant access tests are part of the release gate.

### Memory rules

- Store only explicit, useful facts and preferences that the agent's memory policy allows.
- Each memory has provenance, owner scope, timestamps, retention and confidence or source metadata.
- Sensitive or consequential writes may need user confirmation.
- Retrieval is scoped to tenant, user, agent and permitted category.
- Users can inspect, correct and delete their eligible memories.
- Tenant deletion reaches the database, vector index, object storage, caches and backups, under the published retention policy.

### Knowledge ingestion

Ingestion is an asynchronous platform workflow, separate from agent execution.

&#91;embedded content: knowledge ingestion pipeline · 10 stages\]

A failed ingestion must never show partly indexed content as complete. Jobs are idempotent by source version and pipeline version, and move through explicit states such as `queued`, `scanning`, `parsing`, `chunking`, `embedding`, `indexing`, `ready`, `failed`, `deleting` and `deleted`.

| Knowledge type | Handling |
| --- | --- |
| Static, non-customer-specific agent knowledge | May be versioned and packaged as an immutable artifact |
| Customer or tenant documents | Ingested at run time or by a platform job; stored outside the package |
| Frequently updated content | Incremental ingestion and re-indexing with freshness metadata |
| Private user documents | Tenant- and user-scoped retrieval with permission checks |
| External live data | Fetched through an approved API connector |

### Retrieval

- V1 supports metadata-filtered vector search and keyword search. Hybrid ranking is added where it improves measured recall.
- ACL filters apply inside the retrieval query, and a second authorization check runs on returned chunks before they reach the model.
- The vector index is not an authorization system.
- Memory and knowledge are separate retrieval domains with their own authorization and retention.
- A new embedding model or chunking strategy creates a new index generation, with dual-read or controlled cutover and rollback.
- Source documents and chunks used for a response are recorded where feasible, so the agent can cite them.

### Backups and recovery

PostgreSQL uses managed backups and point-in-time recovery. Redis is rebuildable; a Redis lock alone must never authorize a side effect or guarantee uniqueness. Database uniqueness constraints and idempotency keys do that. RPO and RTO are set operationally and tested.

## 13. Exposure: REST, MCP and A2A

All three protocols call one canonical execution API. The adapters translate transport and lifecycle; they hold no agent logic of their own.

&#91;embedded content: protocol exposure · 3 adapters, 6 canonical operations\]

| Operation | What it does |
| --- | --- |
| `create_run` | Validates and admits an execution; returns an execution ID |
| `get_run` | Returns state, progress and result metadata |
| `get_result` | Returns the validated final result or artifact references |
| `cancel_run` | Requests cancellation |
| `resume_run` | Resumes only when an authorized signal or approval is available |
| `list_runs` | Lists runs the caller is authorized to see |

### Protocol notes

- A shared JSON Schema helps with validation and documentation. It does not replace each protocol's own authentication, lifecycle, transport, version negotiation, errors and notifications.
- **MCP `2026-07-28`** has a stateless core. Do not depend on transport sessions or sticky routing to keep agent state; use server-minted execution handles. Treat MCP Tasks as an extension with its own support negotiation.
- **A2A `1.0.0`** has its own task, artifact, streaming, push-notification and authentication semantics. Map the canonical model onto them; do not build an A2A-shaped REST wrapper.
- Both versions are subject to a final SDK and interoperability check at implementation time. See the [MCP 2026-07-28 release notes](https://blog.modelcontextprotocol.io/posts/2026-07-28/) and the [A2A 1.0.0 specification](https://a2a-protocol.org/v1.0.0/specification).

### Long-running tasks

A request that may exceed the synchronous budget returns an accepted response with a task ID and status URL. The caller can poll, subscribe where supported, or receive a signed webhook.

### Webhook security

- Sign outbound webhooks with a per-customer secret or asymmetric key; include event ID, timestamp and delivery attempt.
- Support replay detection, bounded retries, a delivery log and a redacted payload view.
- Validate callback destinations at configuration time and at delivery time. Block loopback, link-local, private, reserved and cloud-metadata ranges, and recheck DNS to stop rebinding.
- Restrict redirects or revalidate each redirect target.
- Never put credentials or unneeded sensitive data in a payload.

### Canonical errors

`invalid_input`, `not_authenticated`, `not_authorized`, `connection_required`, `rate_limited`, `budget_exceeded`, `limit_reached`, `approval_required`, `execution_not_found`, `execution_cancelled`, `execution_timed_out`, `connector_error`, `model_provider_error`, `internal_error`.

Adapters map these to each protocol's own status and error shape. Error messages must not expose secrets, provider credentials, stack traces or cross-tenant information.

## 14. Gateway, billing and model proxy

The gateway is the single entry point for hosted agent calls, and the model proxy is the single route to model providers. Billing sits between them as an atomic reservation process over an append-only ledger.

### What the gateway does

1. Authenticates callers by API key, OAuth or service identity. An API key is not a user identity unless explicitly bound to one.
2. Resolves tenant, user, organization and calling application from trusted identity data.
3. Authorizes access to the requested agent version and operation.
4. Enforces plan, rate and concurrency limits.
5. Atomically reserves an estimated execution budget before work starts.
6. Creates the durable execution and passes trusted context to the orchestrator.
7. Exposes task status and routes results and webhooks.
8. Records admission, authorization and usage events.

### Reservation and settlement

Customers buy credits. The platform maps billable usage to credits with a versioned rate card.

&#91;embedded content: credit reservation and settlement · 8 steps, 1 stop condition\]

The admission reservation alone is not enough for parallel or multi-step runs. Before each billable model or connector operation, the proxy or service atomically reserves that operation's estimated maximum cost. Parallel nodes compete against the same budget, so they cannot both spend the same remaining balance.

- A retry that causes a new provider charge creates a new usage event. A duplicate delivery of the same event is ignored by its unique ID.
- Uncertain provider outcomes stay pending and are reconciled. They are never silently recorded as zero cost.
- In-flight requests can still be charged after a hard limit or cancellation. The platform must measure and disclose this bounded exposure.
- The ledger is append-only. Corrections are adjustment events, not edits.

Billable usage may include model tokens (input, output, cached) and image, audio or video units; connector or vendor charges; execution compute and storage if the plan includes them; and builder token use.

### Who pays

| Rule | Detail |
| --- | --- |
| Owner pays | Usage is charged to the agent owner's account. This is the V1 default. |
| Caller pays | Usage is charged to the authenticated caller's account, if the owner enables it. |

The payer is resolved before execution and recorded in the reservation. A caller cannot change it through input fields. Plan limits may be stricter than the spec's limits but can never loosen them.

### Model proxy

Provider keys never enter agent packages. The proxy is responsible for:

- Provider credential custody and rotation
- Authorization per tenant, caller, agent, execution and node
- Model allowlist and exact model-version enforcement
- Per-execution, per-tenant, daily and monthly budgets
- Provider-specific rate limiting and concurrency control, coordinated across workers
- Streaming, timeout and cancellation handling
- Usage extraction, cost normalization and provider error normalization
- Failover only where the spec explicitly permits it

A spec names the provider and model exactly. Aliases such as `cheap` and `strong` are builder conveniences; the published package resolves them to exact identifiers. Pinning a model ID does not guarantee identical output, so published agents must not promise bit-for-bit reproducibility. A proxy timeout does not prove the provider did not process or bill the request.

## 15. Deployment and cost

A package is built once per version, stored in a signed registry, and pulled by workers that run it in per-run sandboxes. Worker capacity scales on queued work, concurrency and latency targets.

| Profile | Behaviour | Suitable for |
| --- | --- | --- |
| Scale-to-zero | No worker kept warm when idle; the first run may be slower | Infrequent agents |
| Warm pool | A small worker capacity is kept for faster startup | Frequent or latency-sensitive agents |
| Dedicated | Tenant-specific worker pool or deployment | Enterprise isolation or regulated workloads (later tier) |

A profile controls compute, not data isolation. Tenant isolation, per-run sandboxing and authorization apply in every profile.

### Cold starts to measure

- Package image size and pull time
- Worker scheduling time
- Sandbox startup time
- Connector initialization time
- Model first-token latency
- End-to-end first-run latency

The platform must not hold an HTTP request open for an unbounded workflow.

### Cost rules

- Execution compute scales with workload and may reach zero.
- Gateway, orchestrator, database, object storage, secrets, proxy and observability have a baseline cost.
- No separate database or disk per agent by default.
- Usage attribution separates model, connector, compute and storage cost where the plan needs it.
- Budgets and alerts cover queue growth, worker saturation, provider spend and storage growth.

Kubernetes is not a V1 requirement.

## 16. Testing, release and versioning

An agent is tested at build time, before and after deploy, and continuously after publication. Nothing is published without passing the release gate.

| Stage | What runs | Catches |
| --- | --- | --- |
| Structural validation | Schema, graph, permission and limit checks | Invalid or unsafe spec |
| Build-time tests | Mocked connector and model responses, deterministic node tests | Logic errors and broken mappings |
| Behavioural evaluation | Representative and adversarial inputs, schema checks, semantic assertions | Wrong but syntactically valid behaviour |
| Security tests | Tenant boundary, permission, prompt-injection and secret-leak tests | Unauthorized access and unsafe tool use |
| Live test | Limited real connector auth and a controlled canary action | Auth, configuration and runtime issues |
| Post-publish monitoring | Scheduled synthetic tests, error rates, quality drift | API or model changes and regressions |

A test must not pass only because the returned JSON matches a schema. It must check the decisions and side effects that matter. Live tests use dedicated test connections or provider sandboxes, and never send real messages, move real money or change production records unless the user explicitly authorizes a controlled test.

### Release gate

Publication requires:

- All required structural, semantic and security checks pass
- No unresolved critical or high-risk permission finding
- Functional and behavioural tests meet defined thresholds
- Package signature and dependency checks pass
- Spend and timeout limits are configured
- The user confirms the requested permissions and consequential side effects

### Release flow

&#91;embedded content: release flow · 8 steps\]

A running execution stays pinned to the version it started with.

### Versioning rules

- Contract changes are semantic-versioned. Breaking input or output changes need a new major version.
- Prompt, skill, connector, model policy or runtime changes create a new package version, even when the public contract is unchanged.
- Model or provider upgrades are tested against regression suites before rollout.
- Connector action schemas are versioned independently.
- Old versions stay executable only while their runtime, connector and security dependencies are supported.

### Rollback limits

Rolling back a package does not undo external side effects or shared data-schema changes. Schema migrations use expand, migrate, contract sequencing. A rollback is blocked if the old package cannot safely read the current data schema. Re-running an old execution is a new, explicitly authorized execution.

## 17. Security, privacy and observability

Security requirements are release requirements, not optional hardening.

| Area | Requirements |
| --- | --- |
| Identity and access | Authenticate every caller and service-to-service request. Resolve identity from verified tokens. Apply least privilege. Propagate caller identity across agent-to-agent calls. Keep owner and caller permissions distinct. No model or node may raise its own permissions. |
| Secrets | Keep secrets in a vault or managed secrets service. Use short-lived credentials scoped to tenant, user, connection and action. Rotate and support revocation. Keep secrets out of model context, logs, package images and test fixtures. |
| Prompt injection | Treat emails, documents, web and API responses and connector data as untrusted. Keep system policy separate from retrieved content. Validate model-proposed tool calls against the spec and trusted context. Require human approval for high-impact actions. |
| Network and runtime | Restrict outbound access to approved endpoints. Protect metadata services and private ranges from SSRF. Use sandboxing, non-root execution, read-only filesystems and quotas. Scan dependencies and images. Sign packages and verify before execution. |
| Privacy and deletion | Define retention per data category. Support user and tenant deletion across active stores and derived indexes. Define backup expiry. Audit privileged access. Publish what data goes to model and connector providers. |

### Renewable authorization

Runtime identity is durable; execution authorization is short-lived, audience-bound and renewable. On resumption or renewal, the platform rechecks tenant and user status, agent access, connection status, action scopes and policy. A revoked user or connection stops further protected actions. Renewal never widens the original permissions.

### Observability

Every execution produces telemetry correlated by `trace_id`, `execution_id`, `tenant_id`, `agent_id`, `agent_version` and node ID.

- **Recorded:** admission, state transitions and duration; queue wait and worker startup; node start, end, retries and failure class; model provider, model ID, latency, tokens and cost; connector action, latency, status and retries; approvals; budget reservation and settlement; package digest and skill hashes.
- **Never logged:** raw secrets, access or refresh tokens, API keys, authorization headers.
- **Off by default:** full document content and conversation transcripts.
- **Access:** traces are restricted by tenant and role; access to sensitive traces is audited.

OpenTelemetry-compatible traces, metrics and logs are recommended.

### Service-level objectives to define before launch

- Gateway availability and admission latency
- Task acceptance and status API availability
- Temporal task-queue latency, queue wait and sandbox launch latency
- Execution success rate by connector and model provider
- Ingestion completion and connector reconciliation lag
- Usage ledger completeness and billing settlement lag
- Recovery point and recovery time for durable state

The numeric targets are product decisions. They must be measured, not invented in the specification.

## 18. Build order

The engine and platform foundations come before the chat builder. If hand-written specs cannot run safely and reliably, the builder will not fix that.

&#91;embedded content: build order · 13 phases in 4 bands, 1 gate\]

The gate: phases 1 to 8 must prove the runtime and operational controls with manually authored specs. Only then is the builder introduced.

| Phase | What gets built |
| --- | --- |
| 1. Spec schema and deterministic engine | Workflow graph, contracts, permissions, limits, states, validation |
| 2. Durable execution | Temporal workflows and task queues, activity boundaries, checkpoints, retries, timeouts, cancellation, signals, payload references, operation journal |
| 3. Data foundation | PostgreSQL tenant model and RLS, memory schema, object storage, async knowledge ingestion, pgvector, permission-filtered retrieval |
| 4. Connector foundation | Internal connector interface, token vault and connection service, first five connectors |
| 5. Isolated package runtime | Signed OCI packages, sandbox launcher, per-run sandboxes; benchmark hardened containers and gVisor; document the isolation tier |
| 6. Gateway and identity | Authentication, tenant resolution, authorization, rate limits, execution admission |
| 7. Model proxy and usage ledger | Provider adapters, token metering, admission and per-operation reservations, append-only ledger, settlement |
| 8. Testing and observability | Functional, behavioural, security and live tests; traces, alerts, dashboards |
| 9. Builder | Chat to spec, permission review, validation, test generation, bounded repair loop |
| 10. REST API | Canonical execution operations and task lifecycle |
| 11. MCP adapter | Tool discovery and invocation, protocol conformance tests |
| 12. A2A adapter | Agent Card and task lifecycle, protocol conformance tests |
| 13. Advanced capabilities | More connectors, dedicated worker pools, advanced memory, enterprise deployment profiles |

## 19. V1 acceptance criteria

V1 is not ready for paid production until every item below has been demonstrated. Tick each one off as it is proven.

### Execution reliability

- [ ] A worker can be killed mid-run and the task recovers from a safe checkpoint
- [ ] Duplicate admissions with the same idempotency key do not create duplicate executions
- [ ] A connector write is not blindly repeated after an ambiguous timeout
- [ ] Cancellation and deadlines are enforced and visible through the canonical API
- [ ] Long-running tasks survive worker restarts and deployments
- [ ] Temporal workflow code has no nondeterministic external side effects; those run in activities
- [ ] Large payloads are stored outside Temporal history and referenced
- [ ] Parallel branches cannot overspend the execution budget

### Tenant and security isolation

- [ ] Automated tests prove one tenant cannot read another tenant's run, memory, knowledge, connection or artifacts
- [ ] User-supplied tenant or connection IDs cannot override trusted identity context
- [ ] Connector tokens and model keys do not appear in prompts, logs, traces or package images
- [ ] A model cannot invoke a connector action missing from the published spec and caller permissions
- [ ] Sandbox escape and network egress controls are tested against the documented threat model
- [ ] Expired execution authorization renews only after current authorization and connection status are rechecked
- [ ] Webhook delivery cannot reach private, internal or cloud-metadata endpoints
- [ ] Retrieved documents are permission-filtered before the model sees them

### Billing correctness

- [ ] Concurrent reservations cannot overdraw an account
- [ ] Duplicate usage-event delivery does not double-charge
- [ ] Reservations are settled and unused amounts released
- [ ] Provider timeouts with uncertain charges are reconciled or marked pending, never treated as zero cost
- [ ] Every charge traces to a tenant, payer, agent version, execution and provider event
- [ ] Concurrent operations cannot exceed the reserved budget, except for documented in-flight provider billing exposure

### Release and operations

- [ ] Invalid or unsafe specs cannot be published
- [ ] Package signatures and dependency hashes are verified at execution
- [ ] New versions can be canaried and rolled back without corrupting shared data
- [ ] Critical telemetry is correlated across gateway, orchestrator, worker, model proxy and connector services
- [ ] Backup restoration and tenant deletion procedures are tested

## 20. Open decisions and technology choices

Seventeen product and operations choices are still open. Each has a V1 default so it does not block the architecture.

| Decision | V1 default | Validate before |
| --- | --- | --- |
| First five connectors | Chosen from initial customer workflows; need read and write scopes, idempotency, testability | Connector implementation |
| Connector vendor | **Decided:** Activepieces pieces plus custom MCP connectors, behind our own interface ([ADR 0006](../adr/0006-open-source-dependencies.md)) | — |
| Model providers | One primary provider and one optional fallback | Production model proxy |
| Exact model IDs | Pin supported IDs and record provider limitations | Agent publish |
| Orchestrator | **Decided:** self-hosted open-source Temporal, PostgreSQL persistence ([ADR 0005](../adr/0005-temporal-deployment.md)) | — |
| Hosting platform | Managed container platform with isolated jobs, autoscaling, image registry | Runtime implementation |
| Worker isolation tier | **Decided:** per-run sandboxes for untrusted code; gVisor for multi-tenant deployments once benchmarked, hardened containers only with a recorded risk acceptance ([ADR 0010](../adr/0010-agent-packages-and-sandboxes.md)) | Later option: Kata with Firecracker for higher-risk workloads |
| Workflow scheduling | Temporal task queues are authoritative; sandbox launcher provisions environments | Later option: separate dispatch queue only for a demonstrated need |
| Workflow payload storage | Small control metadata in Temporal history; large payloads in object storage | Later option: dedicated payload service if scale or policy requires |
| Database topology | Managed PostgreSQL, one primary deployment, tested backups | First production tenant |
| Tenant RLS strategy | RLS plus application-level authorization | First production tenant |
| Usage and credit pricing | Versioned rate card, append-only ledger, atomic reservations | Paid launch |
| Payer default | Owner pays unless the owner enables caller-pays | External agent access |
| Package export | Not in V1 | Self-hosting launch |
| Dedicated deployment | Enterprise follow-on tier | Enterprise contract |
| Memory retention | Explicit per-agent policy with platform default and user deletion | Customer data ingestion |
| RPO, RTO and SLOs | Set from product tier and operating capability; tested before production | Public launch |

### Technology choices

These are defaults, not hard dependencies. Internal interfaces should stop vendor-specific concepts spreading into the agent spec.

| Area | Initial option | Why |
| --- | --- | --- |
| Builder UI | Next.js | Build-time experience and agent management |
| Platform API | Python FastAPI | Spec validation, control APIs, integration ecosystem |
| Spec validation | JSON Schema + Pydantic | Shared structural and semantic validation |
| Workflow orchestration | Temporal | Authoritative durable workflow state and task queues |
| Database | PostgreSQL | Durable transactional state, tenant scoping, relational metadata |
| Vector search | pgvector plus keyword search | Initial hybrid retrieval path |
| Object storage | S3-compatible API; SeaweedFS reference ([ADR 0006](../adr/0006-open-source-dependencies.md)) | Documents, artifacts, package-adjacent data |
| Cache and locks | Valkey ([ADR 0006](../adr/0006-open-source-dependencies.md)) | Ephemeral coordination only |
| Connector layer | Our interface over Activepieces pieces and custom MCP connectors ([ADR 0006](../adr/0006-open-source-dependencies.md)) | Avoid vendor lock-in in agent contracts |
| Secrets | OpenBao ([ADR 0006](../adr/0006-open-source-dependencies.md)) | Credential custody, access audit, rotation |
| Model proxy | Custom provider adapter service | Central policy and usage accounting |
| Runtime packaging | OCI containers | Portable immutable agent artifacts |
| Execution infrastructure | Managed sandbox jobs and autoscaled workers; evaluate gVisor | Per-run isolation without an always-on container per agent |
| Observability | OpenTelemetry Collector, Prometheus, Jaeger, Grafana and Loki ([ADR 0006](../adr/0006-open-source-dependencies.md)) | Cross-service traces, metrics, logs |
| Agent evaluation | Versioned internal test harness; optional evaluation UI | Behavioural and regression testing |

### External references

- [MCP 2026-07-28 release notes](https://blog.modelcontextprotocol.io/posts/2026-07-28/) and the [MCP specification](https://modelcontextprotocol.io/specification/latest)
- [A2A 1.0.0 specification](https://a2a-protocol.org/v1.0.0/specification)
- [Temporal documentation](https://docs.temporal.io/)
- [PostgreSQL documentation](https://www.postgresql.org/docs/) and [pgvector](https://github.com/pgvector/pgvector)
- [OpenTelemetry](https://opentelemetry.io/docs/)
- [OCI image specification](https://github.com/opencontainers/image-spec)

The repository should record the exact release or commit each adapter uses.

## 21. Cautions and example payloads

Nine things the design must never be mistaken for:

- A valid JSON output is not proof the agent did the right thing.
- A fixed workflow sequence is not proof that model outputs are deterministic.
- A package containing an engine is not a reason to put customer data or credentials in it.
- A container restart is not a safe retry strategy for external writes.
- A vector database is not an authorization boundary.
- A model proxy timeout is not proof the provider did not process or bill the request.
- A package rollback does not undo side effects already made in external systems.
- A queue alone does not give durable workflow semantics.
- Scale-to-zero workers do not make the whole platform free while idle.

### Example execution envelope

Trusted platform services create the envelope. Caller-supplied fields cannot override its identity or policy fields. It is a short-lived authorization artifact, not the durable identity record of the workflow.

```json
{
  "execution_id": "exec_01J...",
  "idempotency_key": "idem_01J...",
  "tenant_id": "tenant_123",
  "principal": { "type": "user", "id": "user_456" },
  "caller": { "type": "api_key", "id": "caller_789" },
  "agent": {
    "id": "agent_abc",
    "version": "2.1.0",
    "package_digest": "sha256:..."
  },
  "limits": {
    "max_duration_seconds": 600,
    "max_model_cost": 0.50,
    "max_connector_calls": 20,
    "max_parallel_nodes": 4
  },
  "connections": [
    {
      "connector": "gmail",
      "connection_id": "conn_123",
      "allowed_actions": ["messages.search", "messages.send"]
    }
  ],
  "trace_id": "trace_01J...",
  "issued_at": "2026-11-13T00:00:00Z",
  "expires_at": "2026-11-13T00:05:00Z"
}
```

The worker checks the envelope signature and expiry, then gets real short-lived credentials from the connection service when it runs an authorized connector action.

### Example usage event

```json
{
  "usage_event_id": "usage_01J...",
  "execution_id": "exec_01J...",
  "tenant_id": "tenant_123",
  "payer_id": "tenant_123",
  "agent_id": "agent_abc",
  "agent_version": "2.1.0",
  "node_id": "classify_transactions",
  "provider": "provider_name",
  "model_id": "exact-model-identifier",
  "input_tokens": 1200,
  "output_tokens": 400,
  "cached_input_tokens": 200,
  "provider_cost": 0.004,
  "provider_currency": "USD",
  "rate_card_version": "2026-11-01",
  "event_status": "recorded",
  "attempt": 1,
  "occurred_at": "2026-11-13T00:00:15Z"
}
```

Both payloads are illustrative. When a provider bills by audio, image, video or time, those units are kept as they are, not forced into token fields.
