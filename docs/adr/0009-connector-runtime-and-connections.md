# 0009. Connectors: catalog, piece runtime, MCP connectors and connections

- Status: accepted
- Date: 2026-11-17
- Issue: [#97](https://github.com/Sarathi-Inc/agent-builder/issues/97)

## Context

ADR 0006 chose **Activepieces pieces** for tool integrations and **custom MCP connectors** for anything else. The technical guide (§11) requires:
- every connector behind one internal interface (authentication, token refresh, validation, rate limits, retries, idempotency, cancellation, error normalisation, health checks, audit);
- a catalog the builder picks from, but can't extend;
- credentials in OpenBao;
- connections bound at run time from trusted context.

Phase 4 has to decide how pieces actually run, where credentials live, and how a run gets the right connection. The facts below were checked on 2026-11-17.

- **Licence.** The Activepieces repository is MIT, except `packages/ee/` and `packages/server/api/src/app/ee`. Those are under a commercial licence that needs an Enterprise subscription for production use. The pieces framework and the community pieces sit outside both, so they're MIT.
  - **However, the npm packages declare no `license` field** (`@activepieces/pieces-framework` 0.32.0, `@activepieces/shared`, `piece-gmail`, `piece-slack`, `piece-twitter`).
  - **Pieces are published as pre-built bundles** (`piece-gmail` is 2.4 MB) with their third-party dependencies inlined, and no dependency list.
- **Runtime.** In Activepieces, pieces run inside its *engine*, a single JavaScript file that the Activepieces server's workers launch per job. Those workers pull jobs from a Redis/BullMQ queue. The engine supplies a piece's `run(context)` with:
  - `auth` and `propsValue`;
  - a key-value `store`, `files`, `connections`, `flows`, `tags` and `project`;
  - `server: {apiUrl, publicUrl, token}` for Activepieces' own API;
  - `run: {stop, respond, createWaitpoint, …}` for pause and resume.
- **MCP.** The Python `mcp` SDK (2.3.0) is MIT.

## Decision

### 1. One connector interface, one catalog

Every connector, whether a piece or an MCP server, is a **catalog entry**: ID, version, kind, auth type, and actions. Each action declares:
- its input and output JSON Schemas;
- whether it **writes**;
- whether the provider honours an **idempotency key**;
- its scopes;
- its rate-limit class.

The catalog is checked into the repo (`connectors/catalog/`), reviewed, and versioned per connector, like the `platform` connector in `agent_spec.catalog` (ADR 0008). The validator checks each spec's `connectors` against it. That includes a write action used without `side_effects: true`, and an approval rule for each write (acceptance #24: a model can't call an action that isn't in the published spec and the caller's permissions).

### 2. Pieces run in our own small Node.js host, not the Activepieces server

The **piece runtime** is a small Node.js service of ours (Node 22 LTS, MIT/Apache dependencies only). It loads vetted piece bundles and runs **one action per request**. The worker's connector activity calls it over a local, authenticated channel.

It implements only the parts of the context a request-response action needs:

| Context | Ours |
| --- | --- |
| `auth`, `propsValue` | The connection's credential for this call only, and the validated input |
| `store` | Per call, in memory. Pieces that need durable state across runs aren't admitted. |
| `files` | Written under the tenant's object-storage prefix (ADR 0007), returned as references |
| `server`, `flows`, `connections`, `project`, `tags`, `agent` | Not provided. Pieces that use them aren't admitted. |
| `run.stop`, `run.respond` | No-ops. `createWaitpoint` and pause are refused: waiting is the workflow's job (`wait` and `approval` nodes). |
| `executionType` | Always `BEGIN` |

**Why not run the Activepieces server?** It would bring a second orchestrator, a Redis-compatible queue and its own connection store, and its connection management sits close to the `ee` code. We need only the action calls.

**Only conformant pieces are admitted:** a piece joins the catalog only after an automated **conformance test** shows its actions run on our context. Triggers are out of scope for phase 4.

### 3. Pieces are built from source at pinned commits

We don't consume the npm bundles. For each adopted piece, we **build it from the MIT repository at a pinned commit, with its lockfile**, and produce:
- a CycloneDX SBOM;
- a licence report checked against `licenses.toml`;
- the bundle's SHA-256.

All of this is recorded in `connectors/pieces.lock`. The runtime refuses a bundle whose hash doesn't match (acceptance #36; signatures follow in phase 5). This also makes every dependency's licence visible, which the npm bundles hide.

### 4. Custom MCP connectors behind the same interface

An MCP connector is an MCP server, reached over stdio (in the sandbox) or streamable HTTP. Only the tools its catalog entry lists can be called, with their declared schemas.
- Tool results are **data, never instructions** (§17).
- MCP `prompts`, `resources` and sampling aren't used.
- The server gets its credential the same way a piece does.

### 5. Connections and credentials

- **A tenant-owned `connections` table** (ADR 0007), holding:
  - the connector ID, the auth type and the scopes granted;
  - an owner: one principal, or the whole tenant, with explicit sharing;
  - a status: `active`, `needs_reauth`, `revoked` or `error`;
  - health, and timestamps.

  **No secret is ever stored in PostgreSQL.**
- **Secrets live in OpenBao KV v2** at `connections/<tenant>/<connection>`. The worker reads them just in time, under a policy scoped to that path prefix.
  - **Credentials never enter workflow history, logs, traces or prompts** (acceptance #23). The connector activity fetches the secret itself and passes it only to the runtime for that call.
  - Redaction tests check every store.
- **OAuth2:** authorisation code with PKCE, using the piece's own `authUrl`, `tokenUrl` and scopes.
  - Refresh is *single-flight* per connection, behind a database lock, so two workers can't race a rotating refresh token.
  - An expired authorisation is renewed only after rechecking that the connection is still active and allowed (acceptance #26).
  - A refresh that fails as unauthorised marks the connection `needs_reauth`.
- **Binding at run time.** The run's trusted context gains **connection bindings**: `{spec connector name: connection ID}`. Bindings are chosen at admission, and checked to be in the tenant, active, of the right connector, and usable by the principal. They come from trusted context only; the spec and the run input can't name a connection (acceptance #22).
- **Deletion.** Tenant and user deletion (#82) also delete their connections' OpenBao secrets, and revoke tokens at the provider where it supports revocation.

### 6. Errors, retries and writes

- **The runtime normalises provider errors to canonical codes.**
  - 401 becomes `not_authenticated`, and the connection moves to `needs_reauth`.
  - 403 becomes `not_authorized`.
  - 429 becomes `rate_limited`, with `Retry-After`.
  - Validation errors become `invalid_input`.
  - Others become `connector_error`.
- Retries follow the spec's retry policy. Permanent authorisation and validation failures are never retried.
- **Retries are the workflow's, not a client library's** (added with #103). A 429, or a 403 that is a rate limit, ends the call with the provider's Retry-After. A 5xx on a write's changing request ends it at once. Nothing more leaves the call after that, so a library can't sleep out a rate limit past the timeout or resend a write.
- A catalog entry's `errors` map provider answers that don't fit HTTP statuses, such as Slack's `ok: false` over HTTP 200, and may match on the message alone. A match is the provider's own answer, so a write's outcome is definite.
- **Writes go through the operation journal (#56).** The idempotency key is passed to providers that support it. Every other write is journaled, and an unknown outcome is never retried blindly.

### 7. Phase 4 connectors

1. **Gmail** and **Slack** (OAuth2, read and write actions).
2. **X (Twitter)**, which the earlier review asked about.
3. **One API-key piece**, to cover secret-text auth.
4. **One example custom MCP connector.**

Each comes with a conformance test, fixture-based action tests, and an opt-in live canary test.

As delivered (#103): Gmail, Slack, Resend (the API-key piece) and the Notes MCP example. **GitHub replaced X**, as question 5 allowed. X's piece authenticates with four OAuth 1.0a keys from each user's own X developer app, not a sign-in, so every user would need a developer account. It can be added later as a connector that needs per-user keys.

## Resolved review questions

Accepted by the maintainer on 2026-11-17, with the proposed answers:

1. **Piece runtime:** our own Node.js host. The Activepieces server is not run.
2. **Supply chain:** pieces are built from source at pinned commits, with a lockfile, an SBOM, a licence report and a SHA-256 verified at load. The npm bundles are not used directly.
3. **Secrets:** OpenBao KV v2. Encrypted database columns may be added later as an option for small single-tenant installs.
4. **Connection ownership:** both per-user and tenant-shared connections, from the start.
5. **First connectors:** Gmail, Slack, X, one API-key piece and one MCP example. If X's API access or cost blocks it, GitHub replaces it as the rate-limit test.

## Consequences

- One Node.js service joins the stack. It holds credentials only for the length of a call, and reaches no database or secret store itself. Phase 5 puts it in a sandbox with an egress allow-list per connector.
- The connector catalog grows one reviewed piece at a time. A piece that relies on Activepieces' server features is excluded rather than half-supported.
- We maintain a build pipeline for pieces. In exchange, we know exactly what code and licences we run, and can verify it at execution.
- Specs stay independent of frameworks: nothing about Activepieces or MCP appears in a spec beyond a catalog connector ID.

## Amendment (2026-11-24, #216): connections from the API and the UI

Until #216, connections could be made only from code: nothing outside the platform reached `ConnectionService`. Now people connect accounts and keys through `/v1/connections` and the UI's **Connections** page, and owners and admins choose each agent's connections on its page.

1. **The gateway still never reads a connection secret.** Starting a sign-in, finishing it, signing in again and revoking all read or write secrets. So each runs on a worker, as one short `ConnectionOp` workflow on the `connections` task queue (`agent_worker.connection_ops`). The gateway starts it and waits for the result: the connection's record, and for a sign-in the provider's URL. Each step runs once, never retried, because an authorisation code can't be exchanged twice.
   - **What enters its history:** tenant, principal, connector and name, and for finishing a sign-in the provider's `state` and `code`. The code is single-use and useless without the PKCE verifier, which stays in OpenBao, and the history is encrypted by the payload codec. Tokens never enter it: the activity writes them to OpenBao itself (a test reads the histories to check).
   - **Each workflow is scoped to its tenant**, by its ID and `AgentTenantId`, so tenant deletion deletes its history with the tenant's runs.
2. **A typed-in API key is written by the gateway, create-only.** It's written to OpenBao under a new policy, `connections-gateway`. With `create` and no `update` or `read`, the gateway can't overwrite an existing secret or read one back (checked live against OpenBao), and it can never reach the OAuth clients. Webhook secrets already follow the same pattern (ADR 0012 §7). The key is never in a response, a log or a workflow.
3. **The provider sends the person back to one URL:** the deployment's (`CONNECTIONS_REDIRECT_URI`, the UI's `/connections/callback`). A request can't choose it.
   - Only the person who started a sign-in can finish it, before it expires, and only once. A sign-in link sent to someone else can't connect their account to the sender's connection.
   - Connecting is done by a person. An API key can list connections, but can't make or end them.
4. **Who sees and manages what:**
   - Anyone in a tenant connects their own accounts.
   - Owners and admins also make *shared* connections, for the whole tenant or for named members, and see and manage every shared one.
   - **No one, admins included, sees or manages another person's own connection.** It answers 404, as a missing one does.
   - Binding follows the same rule: an admin binds shared connections and their own, never someone else's (`set_bindings` now checks).
5. **A deployment's OAuth clients** are stored by an operator with `uv run agent-connections oauth-app <connector> --client-id …`. The command asks for the secret rather than taking it as a flag, and writes it to `connections/apps/<connector>`. With Helm, a Job stores them from a Kubernetes Secret on every install and upgrade instead, with a write-only policy (`connections-apps-writer`, #278). Until one is stored, starting a sign-in answers `connection_required` and says which connector has no client.
