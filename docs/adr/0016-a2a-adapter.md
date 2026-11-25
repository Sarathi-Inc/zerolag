# 0016. The A2A adapter

- Status: accepted
- Date: 2026-11-23
- Issue: [#203](https://github.com/Sarathi-Inc/agent-builder/issues/203)

## Context

Phases 1–11 are done. A published agent can be run through REST (ADR 0012), the builder UI (ADR 0013) and MCP (ADR 0015). The technical guide's phase 12 asks for an **A2A adapter**: "Agent Card and task lifecycle, protocol conformance tests" (§18). Its rules for every adapter (§13) still hold:
- **all protocols call one canonical execution API**; an adapter translates transport and lifecycle and **holds no agent logic**;
- **A2A 1.0.0 has its own task, artifact, streaming, push-notification and authentication semantics.** Map the canonical model onto them; **don't build an A2A-shaped REST wrapper.**

MCP lets a *model* use an agent as a tool. A2A lets *another agent* hand an agent a task: an orchestrating agent, another company's agent platform, or a workflow in another A2A system.

### Facts checked on 2026-11-23

- **A2A 1.0.0** ([specification](https://a2a-protocol.org/v1.0.0/specification)):
  - **Agent Card** (§4.4.1): `name`, `description`, `supportedInterfaces`, `version`, `capabilities`, `defaultInputModes`, `defaultOutputModes` and `skills` are required. Optional are `provider`, `documentationUrl`, `securitySchemes`, `securityRequirements`, `signatures` and `iconUrl`. An `AgentInterface` has `url`, `protocolBinding` and `protocolVersion`, and optionally `tenant`. An `AgentSkill` has `id`, `name`, `description` and `tags`.
  - **Discovery:** `https://{domain}/.well-known/agent-card.json` (§8.2, IANA-registered, §14.3). An **extended card**, for authenticated callers, comes from `GetExtendedAgentCard`, which MUST require authentication (§13.3).
  - **Bindings:** JSON-RPC (§9), gRPC (§10) and HTTP+JSON (§11). The spec doesn't say which are required. An agent declares every binding it serves, and they must be equivalent (§5).
  - **Operations:** `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask`, `SubscribeToTask`, four push-notification config operations, and `GetExtendedAgentCard`. `SendMessage` blocks until a terminal or interrupted state unless `returnImmediately` is set. `ListTasks` is cursor-paged (50 by default, 100 at most), newest first.
  - **Task states:** `SUBMITTED` and `WORKING`; the terminal `COMPLETED`, `FAILED`, `CANCELED` and `REJECTED`; and the interrupted `INPUT_REQUIRED` and `AUTH_REQUIRED`.
  - **Parts:** each is `text`, `raw`, `url` or `data` (any JSON). **Final outputs go in Artifacts.** `messageId` is required and client-chosen. `taskId` is server-generated. A `contextId` the client sends must be kept and returned.
  - **Errors** (JSON-RPC codes): `TaskNotFound` −32001, `TaskNotCancelable` −32002, `PushNotificationNotSupported` −32003, `UnsupportedOperation` −32004, `ContentTypeNotSupported` −32005, `InvalidAgentResponse` −32006, `ExtendedAgentCardNotConfigured` −32007, `ExtensionSupportRequired` −32008, `VersionNotSupported` −32009. A resource the caller may not see is reported as not found.
  - **Versions:** an `A2A-Version` header (`1.0`). An empty one means 0.3; one not served is `VersionNotSupported`.
  - **Security** (§7, §13): the server MUST authenticate every request and check authorization on every operation, **before any query**, scoping results to what the caller may see. Push-notification webhooks MUST carry the configured credentials, and the agent SHOULD refuse private and loopback webhook URLs.
- **The Python SDK `a2a-sdk` 1.3.1** (Apache-2.0, 2026-11-17) implements 1.0. It has Starlette and FastAPI routes for JSON-RPC and HTTP+JSON, agent-card routes with ETags, and an abstract `RequestHandler` (one method per operation). Its `DefaultRequestHandler` keeps tasks in its own store, which we don't want: our runs are the record. Its dependencies are permissive (protobuf BSD-3-Clause; google-api-core and googleapis-common-protos Apache-2.0; json-rpc MIT; culsans ISC).
- **The A2A TCK** ([a2aproject/a2a-tck](https://github.com/a2aproject/a2a-tck), Apache-2.0), latest tag `1.0.0.alpha3`. It reads `{sut}/.well-known/agent-card.json`, tests the bindings the card declares, at MUST, SHOULD and MAY levels.

## Decision

### 1. One A2A agent per published agent, in the gateway

- **Each runnable agent is its own A2A agent,** at `/a2a/agents/{agent_id}`:
  - its card at `/a2a/agents/{agent_id}/.well-known/agent-card.json`;
  - its JSON-RPC endpoint at `/a2a/agents/{agent_id}`.

  One agent, one card, one skill: that's what an A2A client expects to call. A single "front door" agent with many skills would leave the client no standard way to choose one.
- **Mounted in the gateway,** like MCP, so it shares identity, rate limits, admission, the ledger, the audit log and traces. We use the SDK's JSON-RPC routes with **our own `RequestHandler`**, which calls `Runs` and the registry. The SDK's task store is never used. A test checks the adapter imports nothing from the engine or the worker, as for MCP.
- **The version a card describes** is the one a new run gets: the stable release, or the latest published version (`Registry.runnable`, #188).

### 2. Discovery and the Agent Card

- **A card is served only to a caller who may run the agent.** Without credentials the answer is 401, with `WWW-Authenticate` pointing at how to sign in. A tenant's agents aren't public, and a public card would show that an agent exists (review question 1).
- **The domain's `/.well-known/agent-card.json`** is a small public card for the platform. It has no skills, its `securitySchemes`, and a `documentationUrl` explaining that each agent is at `/a2a/agents/{id}`. It names nothing of any tenant's.
- **A card is made from the published spec, never by a model:**
  - `name` and `description` from `metadata`;
  - `version` is the agent's version;
  - one skill: `id` is the agent ID, `tags` are the spec's tags, and the description names who approves, if anyone, and whether the agent changes things (as MCP's tools do, #188);
  - `defaultInputModes` and `defaultOutputModes` are `application/json`, plus `text/plain` when the input takes text (§4);
  - `capabilities`: `streaming: true`, `pushNotifications: false` (§6), `extendedAgentCard: false`;
  - `securitySchemes` and `securityRequirements` as in §3;
  - `supportedInterfaces`: one, `JSONRPC` at `protocolVersion: "1.0"`.
- **The card's input contract** is in the skill's description and in the card's `extensions`. A2A has no field for an input schema, so we publish the contract's JSON Schema in an extension, `io.sarathi/input-schema`, that clients may ignore (review question 6).

### 3. Who's calling: the same identities as REST and MCP

- **Bearer tokens only:** Keycloak access tokens **for the A2A audience** (`agent-builder-a2a`), checked by the gateway's `OidcVerifier`, or the tenant's **API keys**. The tenant and principal come from the credential, never from a request's `tenant` field. A request naming another tenant is not found.
- **The card says so:** `securitySchemes` has `openIdConnect` (the Keycloak discovery URL) and `http` bearer (API keys).
- **Most callers are machines.** An agent calling another agent has no person to sign in, so **API keys are the default for agent-to-agent**, scoped to the agents they may call (ADR 0012). Keycloak's client-credentials tokens carry no organization today. Mapping a service account to a tenant is review question 7.
- **Permissions as REST:** `read_agents` for a card, `run` to send a message, `cancel` to cancel, `see_all_runs` to see others' tasks. Approving never happens over A2A (§5).

### 4. A message starts a run; the task is the run

- **`SendMessage` admits a run** through `Runs.create`, with the usual validation, release, bindings, budget and limits, and `channel: "a2a"` (#191).
  - **The task's `id` is the run's handle.**
  - **`contextId`:** the client's is kept with the run and returned. Without one, the run's handle is used.
- **Input:**
  - **one `data` part** is the input, checked against the contract;
  - **or one `text` part,** when the contract takes exactly one required string property: the text becomes it. An A2A client that only sends text can then call a simple agent;
  - **anything else** (several parts, a file, a `url` part) is `ContentTypeNotSupported`.

  There's no multi-turn: a message naming an existing `taskId` is `UnsupportedOperation`, because a run takes one input.
- **Output:** a succeeded run's result is **one Artifact** with a `data` part (the contract's output), named after the agent. The task's status message says what happened in a sentence.
- **Idempotency:** **`messageId` is the idempotency key**, per principal. A2A requires clients to choose one, unique per message, so a retried message joins its run, and a new message never joins someone else's. That's safer than MCP, where we had to give up on a derived key (#189).
- **Blocking:** `SendMessage` waits up to the synchronous budget (20 s, `A2A_SYNC_SECONDS`), then answers with the task as it stands, `WORKING`, even when `returnImmediately` is false. A run can wait days for a person, and no connection should be held that long. The client follows it with `GetTask` or `SubscribeToTask` (review question 4).

### 5. States, and approvals staying with people

| Run | A2A task state | Status message |
| --- | --- | --- |
| running | `WORKING` | "the agent is working" |
| waiting for approval | **`WORKING`** | "waiting for a support_lead to approve it in the approvals inbox" |
| waiting for a signal | `WORKING` | "waiting for the signal …" |
| needs reconciliation | `WORKING` | "waiting for an operator to reconcile an action whose outcome is unknown" |
| succeeded | `COMPLETED` | with the Artifact |
| failed | `FAILED` | the reason, with the canonical error |
| cancelled | `CANCELED` | |
| refused at admission (input, budget, limits) | no task: a JSON-RPC error | |

**A run waiting for approval is never `INPUT_REQUIRED`.** That state invites the calling agent to answer, and approving is a person's decision in the inbox, never another agent's (ADR 0015 §5, the same reason). `AUTH_REQUIRED` isn't used either.

### 6. Following a task: polling and streaming, no push yet

- **`GetTask`, `ListTasks` and `CancelTask`** map to `Runs.get`, `list` and `cancel`, scoped to the caller before any query.
  - `ListTasks` is cursor-paged as A2A says, from the runs index.
  - Cancelling an ended run is `TaskNotCancelable`.
  - A task the caller may not see is `TaskNotFound`.
- **`SendStreamingMessage` and `SubscribeToTask`** stream the task over SSE: the task first, then a status update each time the run's state changes, and the Artifact when it succeeds. The stream ends when the run ends, or after an hour; reconnecting resubscribes. Server-side, it's the runs view read every few seconds, so no new infrastructure.
- *Amended in #209:* `GetExtendedAgentCard` answers `UnsupportedOperation`, as an operation a card doesn't declare does (A2A §3.3.4), not `ExtendedAgentCardNotConfigured`. A message naming a task the caller can't see is `TaskNotFound` (§3.4.2); one naming their own task is `UnsupportedOperation`. `docs/evals/a2a-tck.md` has what the TCK found. Push notifications are #214.
- **Push notifications aren't in this phase** (`pushNotifications: false`; the config operations answer `PushNotificationNotSupported`). They'd reuse the webhook delivery from #142 and #200 (signed, retried, SSRF-checked), but A2A's per-task config, with credentials the client supplies, is its own piece of work. It's a follow-up issue (review question 3).
- *Amended in #214: push notifications.* Cards say `pushNotifications: true`.
  - **A config is its caller's own.** It's created by `CreateTaskPushNotificationConfig`, or sent with the message that starts the task (`configuration.taskPushNotificationConfig`).
    - It's only for a task the caller started, through that agent's endpoint. Anyone else's task isn't found, operators' included.
    - A config sent with the message is kept before the run can start, so even a run that ends at once is pushed.
    - The same config ID again replaces it. A task takes at most 10.
  - **Its URL is checked as a webhook's is (#27)**, when it's kept and again at every delivery. The operator's `WEBHOOK_ALLOW_HTTP` and `WEBHOOK_ALLOWED_NETWORKS` apply to both.
  - **What authenticates the notifications is sealed.** The token and credentials the client gives are encrypted with the tenant's key, bound to tenant, task and config. Only the worker that sends them opens them. Reading a config back shows its URL and scheme, never them, as a webhook's secret is never shown again.
  - **Delivery is the webhooks'.** When a run waits on a person, needs an operator, or ends, the event the workflow records for webhooks is also recorded for each of the run's push configs. Each is delivered by the same durable workflow: 8 attempts with doubling backoff, and a delivery log (`a2a_push_deliveries`). Headers are A2A's: `X-A2A-Notification-Token`, and `Authorization: <scheme> <credentials>`.
  - **A notification is a `StreamResponse` with one `statusUpdate`:** the task's state, and what it waits on or how it ended. **Never its output.** A client reads that with `GetTask`, which checks its access at that moment. So no run output is stored outside the encrypted payloads.
  - **Updates before a config exists aren't sent.** A config on a task that has ended gets nothing; `GetTask` has its state.
  - **Kept 30 days, then deleted by retention**, with their deliveries. Forgetting a person deletes their configs. Deleting a tenant deletes all of them.

### 7. Errors

- **A2A's own codes where they fit:** `TaskNotFound`, `TaskNotCancelable`, `ContentTypeNotSupported`, `UnsupportedOperation`, `PushNotificationNotSupported` and `VersionNotSupported`.
- **Admission refusals** are JSON-RPC errors carrying the canonical error in `data`, as REST gives it (`invalid_input` with the path, `budget_exceeded`, `rate_limited` with its retry time, `connection_required`, `not_authorized`). No task is created for them.
- **A failed run** is a `FAILED` task, whose status message and metadata carry the canonical error.
- *Amended in #206:* in A2A 1.0 an error's `data` is a list of typed details, the first a `google.rpc.ErrorInfo`. The canonical error is that detail's `metadata`, **all strings** (ErrorInfo's map is string to string: `"retryable": "false"`). The SDK maps an error by its exact class, so refusals other than `invalid_input` (`InvalidParams`, −32602) are `InvalidRequest` (−32600), with the canonical code saying which.

### 8. Metering and observability

As for MCP (#191):
- every A2A request is a gateway request, with rate limits, the audit log and a span carrying `a2a.method` and `agent.id`;
- runs record `channel: "a2a"`, already allowed by migration 0022, and the UI shows **From: A2A**.

### 9. Versions

**A2A 1.0 only.** A request with `A2A-Version` other than `1.0`, or none (which A2A reads as 0.3), is `VersionNotSupported`, naming `1.0`. The SDK has a 0.3 compatibility mode; turning it on is review question 5.

### 10. Tests

- **Contract tests** with the SDK's own client against the mounted endpoint:
  - cards and their auth;
  - messages (data, text, unsupported parts), with idempotency by `messageId`;
  - fast and slow runs; waiting for approval as `WORKING`;
  - `GetTask`, `ListTasks` (paging, scoping), `CancelTask`;
  - streaming;
  - errors and versions;
  - tenant isolation, and keys limited to some agents.
- **The A2A TCK** (`1.0.0.alpha3`, JSON-RPC) against one agent on the local stack, at the MUST level and then SHOULD. Results are recorded and expected failures baselined, as for MCP's suite.
- **Live:** the SDK's client as a calling agent with an API key, through to a result and an approval wait; then an orchestrating agent built with the SDK's client calling two of the tenant's agents in turn.
- **Mutation checks** on the guards: the audience, the tenant from the credential, scoping before queries, `messageId` dedupe, and that no state invites an answer to an approval.

## Consequences

- Any A2A client or agent platform can hand the tenant's agents tasks, with the tenant's permissions, limits, approvals and costs. Nothing about an agent changes to be callable.
- One agent per card keeps clients simple, and each agent's card is exactly its published spec.
- Cards aren't publicly discoverable. A caller needs a credential and the agent's URL, which an admin shares, as for an API.
- Push notifications wait for a follow-up; until then, clients poll or stream.
- A second SDK (`a2a-sdk`) and its protobuf dependencies join the gateway.

## Rejected alternatives

- **One A2A agent for the whole tenant, with each published agent as a skill.** A2A gives a client no standard way to pick a skill, so routing would be by our own convention.
- **Public cards.** They would show a tenant's agents to anyone who could guess an ID.
- **The SDK's `DefaultRequestHandler` and task store.** Tasks would live in two places, and the SDK's store would drift from the runs.
- **`INPUT_REQUIRED` for approvals.** The calling agent would be invited to approve its own action.
- **Holding `SendMessage` open until a run ends.** Runs can wait days for a person.

## Review questions

Accepted as proposed on 2026-11-23: every question takes the proposed answer.

1. **Cards:** served only to callers who may run the agent (proposed), or a public minimal card per agent, with the details in an authenticated extended card?
2. **Bindings:** JSON-RPC only for now (proposed), or HTTP+JSON too (about a day more; the SDK has its routes)? gRPC isn't proposed.
3. **Push notifications:** a follow-up issue after this phase (proposed), or in this phase (about 1½ days more)?
4. **The synchronous budget:** 20 s, then a `WORKING` task (proposed), even when the client didn't set `returnImmediately`?
5. **Versions:** 1.0 only (proposed), or 0.3 compatibility too, for older clients?
6. **The input schema** in a card extension, `io.sarathi/input-schema` (proposed), or only in the skill's description?
7. **Machine callers:** API keys (proposed), or also Keycloak client credentials mapped to a tenant (a service account's organization), about a day more?
8. **Issues:** five, in this order, about 4–5 days in all:
   1. the endpoint, identity and cards;
   2. `SendMessage` and `GetTask`: input, output, idempotency and errors;
   3. `CancelTask`, `ListTasks` and streaming;
   4. metering, traces and the `a2a` channel;
   5. the TCK, a live check and the walkthrough.
