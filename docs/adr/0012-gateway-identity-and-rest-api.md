# 0012. The gateway, identity, and the REST API

- Status: accepted
- Date: 2026-11-20
- Issue: [#136](https://github.com/Sarathi-Inc/agent-builder/issues/136)

## Context

Runs can only be started from Python code today. Nothing authenticates a caller, and the trusted context (tenant, principal, grants, connection bindings) is built by hand in tests. The technical guide asks for:
- **one gateway**, the single entry point (§5, §14). It:
  - authenticates callers: API key, OAuth or service identity, where an API key isn't a user identity unless explicitly bound to one;
  - resolves the tenant, user and application from trusted identity data;
  - authorises the operation and the agent version;
  - enforces plan, rate and concurrency limits;
  - admits the run, and passes trusted context to the orchestrator.

  **Nothing in the request body is trusted for identity**: not the tenant, the connections, the roles or the budgets;
- **one canonical execution API** that REST, MCP and A2A all call (§13). It has six operations (`create_run`, `get_run`, `get_result`, `cancel_run`, `resume_run`, `list_runs`), canonical errors with no secrets or cross-tenant detail, accepted-with-task-ID for long runs, and signed webhooks to validated destinations;
- the technology table's **"Platform API: Python FastAPI"**;
- acceptance criteria:
  - #16: cancellation and deadlines are visible through the API;
  - #22: user-supplied tenant or connection IDs change nothing;
  - #24: a model can't call an action outside the spec *and* the caller's grants;
  - #26: an expired execution authorization renews only after a recheck;
  - #27: webhooks can't reach private endpoints;
  - #35: invalid or unsafe specs can't be published.

The engine already has what admission needs, and the gateway supplies it from trusted data:
- `RunContext` (tenant, principal, `connector_actions`, `connections`);
- `TemporalEngine.from_package`;
- the rate card;
- the ledger and its limits.

### Facts checked on 2026-11-20

- **Keycloak** is Apache-2.0, on the GitHub repository's licence. Release 26.8.2 came out on 2026-11-05. It's a full OIDC provider with organisations, roles and service accounts, self-hosted.
- **Zitadel** moved from Apache-2.0 to AGPL-3.0 with v3 in 2025.
- **Ory Hydra and Kratos** are Apache-2.0, but they're two services that need to be assembled.
- **FastAPI** is MIT. It runs on Starlette (BSD) and uvicorn (BSD), and generates OpenAPI.

## Decision

### 1. The gateway service

`packages/gateway` is a FastAPI service, and the only public entry point. It hosts:
- the REST API (§4), the first adapter; MCP and A2A follow in phases 11 and 12, over the same canonical layer;
- the publish and administration endpoints (§3).

It's stateless. Its state is in the platform database (agents, API keys, members, idempotency, webhooks, audit) and in Temporal.

### 2. Identity: OIDC tokens, or API keys

- **People and applications sign in with OIDC.** The gateway checks every bearer token:
  - the issuer, the audience and the signature, against cached JWKS;
  - the expiry and the not-before time.

  The local stack and the reference deployment use **Keycloak 26.8**. Any OIDC provider works: the gateway needs only an issuer URL, an audience, and which claims hold the user and their organisation.
- **The tenant comes from a mapping, never from the request.** The token's organisation claim maps to a platform tenant through a table the tenant's administrators manage (`tenant_identities`). A token with no mapped organisation is `not_authenticated`.
- **API keys are for services.** A tenant administrator creates one, and it's shown once. It's stored as a SHA-256 hash with a lookup prefix. It is bound to:
  - the tenant;
  - a set of grants: which agents, which operations, which connector actions;
  - optionally, a principal it acts as.

  It's never a user unless explicitly bound to one. Keys can be revoked and can expire, and every use records when it was last used.
- **What every request gets:** an `Identity` of tenant, principal, kind (user or service) and grants. That becomes the run's `RunContext`. Tenant, principal, connections and grants in a body or query string are ignored, and tests prove it (#22).

### 3. Authorisation, and what can be published

- **Roles per tenant member:** `owner`, `admin`, `publisher`, `operator` and `member`. They come from the token's role claim or the member table. Each operation names the roles that may perform it:
  - `member` runs agents and sees its own runs;
  - `operator` sees all the tenant's runs, approves and cancels;
  - `publisher` publishes agent versions;
  - `admin` manages members, keys and webhooks.

  A spec's approval rules name the roles that may approve. The gateway checks the approver holds one, and the engine checks it again.
- **Agents are published per tenant.** A published version is a row in `agents`: the tenant, the agent ID and version, and the package reference pinned by digest. Publishing does all of this, or the request is refused (#35):
  - runs strict validation against the deployment's catalog;
  - refuses warnings as well as errors;
  - checks the rate card prices every model, and the model catalog allows it;
  - builds and signs the package (ADR 0010);
  - records it.

  A version never changes after publishing.
- **Connector actions are the intersection (#24):** the spec's grants, and the caller's. A member's grants come from their role, a key's from the key. The result goes in `RunContext.connector_actions`, which the engine already enforces.
- **Connection bindings come from the tenant's configuration (#22).** Each published agent has its bindings (spec connector name → connection), set by an administrator and checked at admission (`check_bindings`). A run's input can't name a connection.

### 4. The REST API, v1

| Operation | REST |
| --- | --- |
| `create_run` | `POST /v1/agents/{agent_id}/runs` (the latest published version, or `?version=`). An `Idempotency-Key` header joins a retry to the same run. The response is `201` with the run if it settles within the synchronous budget, otherwise `202` with its ID and status URL |
| `get_run` | `GET /v1/runs/{id}`: status, progress, pending approvals or waits, deadline, and the charges so far and still possible (`Ledger.exposure`) |
| `get_result` | `GET /v1/runs/{id}/result`: the validated output, or the error |
| `cancel_run` | `POST /v1/runs/{id}/cancel` |
| `resume_run` | `POST /v1/runs/{id}/approvals/{instance}`, and `POST /v1/runs/{id}/signals/{instance}` |
| `list_runs` | `GET /v1/runs`: the caller's own runs, or the tenant's for operators. Paginated, filterable by agent and status |

- **Canonical errors become HTTP statuses:**

  | Code | HTTP |
  | --- | --- |
  | `invalid_input` | 422 |
  | `not_authenticated` | 401 |
  | `not_authorized` | 403 |
  | `execution_not_found` | 404 |
  | `rate_limited` | 429, with Retry-After |
  | `budget_exceeded`, `limit_reached` | 402 |
  | `approval_required`, `execution_cancelled` | 409 |

  The body is `{error: {code, message, retryable}}`, and messages never carry secrets, stack traces or other tenants' details. **Another tenant's run is `execution_not_found`, never `not_authorized`**, so a run ID reveals nothing.
- **Deadlines and cancellation are visible (#16):** `deadline_at`, `status: cancelled` or `failed`, and `reason: timeout | cancelled` are on every run.
- **The OpenAPI document** is generated, published and versioned. A breaking change needs `/v2`.

### 5. Admission and limits

`create_run` runs these in order:
1. authenticate;
2. authorise the operation and the agent;
3. apply the caller's and tenant's limits (§6);
4. resolve the published version, its package and its bindings;
5. pin the rate card;
6. check the tenant can cover the run's first call (the ledger reserves per operation from there);
7. start the run from its package.

The run's context carries an **authorisation that expires** (one hour by default). After it expires, the worker rechecks before the next connector call (#26): the principal is still a member, still holds the grant, and the connection is still active. Only then does it renew; otherwise the call is `not_authorized` and the run stops there.

### 6. Rate and concurrency limits per caller

Per key and per member, as token buckets in Postgres, as for providers (ADR 0011 §6). Plus a cap on each tenant's concurrent runs. Over either, the request is `429` with Retry-After. Plan limits can only tighten a spec's limits, never loosen them.

### 7. Webhooks

A tenant registers a destination and gets a signing secret, kept in OpenBao.
- **What's sent:** an event when a run finishes, waits for approval, or needs reconciliation. It carries the event ID, timestamp and attempt, signed with HMAC-SHA256. It never contains credentials, or more of the output than the tenant asked for.
  - *Amended in #200:* **an agent's emit step is an event too, `agent.emit`**, with the run, agent, node, destination and what the step sends (`payload`). A webhook that takes `agent.emit` gets the payload: it's the event, so subscribing is asking for it. Its ID is the step's, so it's recorded and sent once. With no webhook taking it, the step fails (`connection_required`), so nothing is reported sent that isn't on its way. The delivery log hides the payload, as it hides outputs.
- **Destinations are checked twice (#27),** at registration and at every delivery, after DNS resolution. Loopback, link-local, private, reserved and metadata addresses are refused. The connection goes to the address that was checked, and redirects aren't followed.
- **Retries** are bounded, with backoff, and recorded in a delivery log with a redacted payload view.
- **Delivery is a Temporal activity,** so it's durable.

### 8. A stack you can use

`agent-worker serve` is a deployable worker entry point, configured from the environment, wiring:
- Temporal and the database;
- the model proxy, the ledger and the limits;
- the sandbox launcher;
- the connections and the catalog.

The local stack runs Keycloak, the gateway and the worker, so a person can sign in, publish an agent, run it on a real model, approve it, and see what it cost, all on a laptop.

## Consequences

- **One door,** where identity is decided once, and the engine's trusted context finally comes from trusted data.
- **More services in the local stack** (Keycloak, the gateway, the worker), but each is open source, self-hosted, and already the reference choice.
- **The identity provider stays swappable:** any OIDC provider, configured by issuer, audience and claims. Keycloak is the reference, not a dependency of the code.
- **MCP and A2A, in phases 11 and 12, are adapters** over the same canonical layer. They add no new authorisation.

## Resolved review questions

Accepted by the maintainer on 2026-11-20, with the proposed answers:

1. **Identity provider:** Keycloak as the reference, behind standard OIDC so any provider works. *Alternatives:* Ory (two services to assemble), or Zitadel (now AGPL-3.0).
2. **Tenant from the token:** an organisation claim mapped through a platform table. *Alternative:* a custom `tenant_id` claim, which is simpler but puts tenancy in the identity provider's hands.
3. **API keys:** hashed in Postgres with a lookup prefix. *Alternative:* keys as OIDC client credentials in Keycloak, which needs no table of our own but is harder for tenants to self-serve.
4. **How long an execution's authorisation lasts:** one hour, rechecked and renewed before a connector call after that. *Alternative:* renew on every call, which is safer but costs one database read per call.
5. **Order:** the gateway with identity and the REST API first; then publishing and admission; then limits, renewal and webhooks; then the deployable stack. *Alternative:* the deployable worker first, so the stack runs before it's secured.

## Implementation

| Issue | Scope |
| --- | --- |
| [#137](https://github.com/Sarathi-Inc/agent-builder/issues/137) The gateway and identity | `packages/gateway` (FastAPI); OIDC validation; tenant mapping; API keys; `Identity`; audit of every authenticated request; Keycloak in the local stack (#22) |
| [#138](https://github.com/Sarathi-Inc/agent-builder/issues/138) Authorisation and publishing | Roles; the agent registry; publish (strict validation, pricing, packaging, signing) (#35); grants as the intersection (#24); bindings per published agent |
| [#139](https://github.com/Sarathi-Inc/agent-builder/issues/139) The REST API v1 | The six operations; idempotency; 201 or 202; canonical errors to HTTP; run visibility; deadlines and cancellation (#16); OpenAPI |
| [#140](https://github.com/Sarathi-Inc/agent-builder/issues/140) Limits per caller | Token buckets per key and member; a concurrent-run cap per tenant; plan limits |
| [#141](https://github.com/Sarathi-Inc/agent-builder/issues/141) Execution authorisation renewal | Expiring authorisation in the run's context; a recheck before renewing (#26) |
| [#142](https://github.com/Sarathi-Inc/agent-builder/issues/142) Webhooks | Signed events; destination checks at registration and delivery; retries; a delivery log (#27) |
| [#143](https://github.com/Sarathi-Inc/agent-builder/issues/143) A stack you can use | `agent-worker serve`; the gateway, worker and Keycloak in the local stack; an end-to-end walkthrough |
