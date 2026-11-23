# 0015. The MCP adapter

- Status: accepted
- Date: 2026-11-23
- Issue: [#185](https://github.com/Sarathi-Inc/agent-builder/issues/185)

## Context

Phases 1–10 are done. A published agent can be run through the REST API (ADR 0012) and the builder UI (ADR 0013). The technical guide's phase 11 asks for an **MCP adapter**: "tool discovery and invocation, protocol conformance tests" (§18). Its rules for every adapter (§13):
- **all protocols call one canonical execution API** (`create_run`, `get_run`, `get_result`, `cancel_run`, `resume_run`, `list_runs`). An adapter translates transport and lifecycle and **holds no agent logic of its own**;
- **MCP `2026-07-28` has a stateless core.** Don't depend on transport sessions or sticky routing: use **server-minted execution handles**. Treat MCP Tasks as an extension with its own support negotiation;
- a request that may outlast the synchronous budget returns at once with a task ID the caller can poll.

With MCP, other AI apps (Claude Code, Claude Desktop, IDEs, other agents) can use a tenant's published agents as tools.

### Facts checked on 2026-11-23

- **MCP 2026-07-28** ([release notes](https://blog.modelcontextprotocol.io/posts/2026-07-28/)):
  - `initialize` and `Mcp-Session-Id` are removed. Each request carries its protocol version, client identity and capabilities in `_meta`; `server/discover` is optional. Any request can reach any instance;
  - for state across calls, a tool mints a handle that the model passes back;
  - Streamable HTTP requests carry `Mcp-Method` and `Mcp-Name` headers, so a gateway can route and meter without parsing bodies. HTTP+SSE is deprecated;
  - **Tasks** moved to the `io.modelcontextprotocol/tasks` extension (`tasks/get` polls; `tasks/update` is new; notifications use `subscriptions/listen`);
  - **multi round-trip requests:** a server can answer `resultType: "input_required"` and the client retries with `inputResponses`. This replaces server-initiated elicitation and sampling;
  - list results carry `ttlMs` and `cacheScope`, in a deterministic order;
  - authorization: the authorization server returns `iss` (RFC 9207); Dynamic Client Registration is deprecated in favour of **Client ID Metadata Documents** (CIMD).
- **The Python SDK `mcp` 2.3.0** (MIT, released 2026-10-02) is already a dependency (the MCP connector host, ADR 0010). It serves 2026-07-28 statelessly over HTTP (`mcp/server/_streamable_http_modern.py`), protects multi-round-trip state (`request_state.py`), acts as an OAuth resource server (`TokenVerifier`, `ProtectedResourceMetadata`), and has an extension framework (SEP-2133: `MethodBinding` for new methods such as `tasks/get`). **It doesn't ship the Tasks extension itself.**
- **Conformance:** `@modelcontextprotocol/conformance` (MIT) is at `0.1.16`; its 2026-07-28 server scenarios are in `0.2.0-alpha.12` (2026-10-01).
- **Keycloak 26.8.2** (our version) documents itself as an [MCP authorization server](https://www.keycloak.org/26.7/securing-apps/mcp-authz-server). CIMD is **experimental** (`--features=cimd`, plus a client policy). Resource indicators (RFC 8707) weren't supported in 26.7; 26.8 is unverified.

## Decision

### 1. One endpoint, in the gateway

- **`POST /mcp`** on the gateway, built with the SDK's `MCPServer`, served **statelessly** (2026-07-28 Streamable HTTP, JSON responses). It is mounted in the gateway's app, so it shares its identity, rate limits, admission, ledger and audit, and every instance can answer any request.
- **Protocol versions:** 2026-07-28 only. An older client gets the SDK's version error, which names the supported version. Supporting 2025-11-25 sessions too is review question 1.
- **No agent logic:** each tool calls `RunService` (`create`, `get`, `result`, `cancel`, `list`) and the registry, exactly as REST does. A test checks the adapter imports nothing from the engine or the worker.

### 2. Who's calling: the same identities as REST

- **The MCP endpoint is an OAuth resource server.** `/.well-known/oauth-protected-resource` names Keycloak as the authorization server. A 401 carries `WWW-Authenticate` with that metadata URL, so MCP clients find where to sign in.
- **Tokens:** Keycloak access tokens whose audience is the MCP resource (`agent-builder-mcp`), checked by the gateway's `OidcVerifier`, or the tenant's **API keys** (ADR 0012) for headless clients. The tenant, principal and roles come from the token, never from a tool's arguments (acceptance #22).
- **Client registration:** a pre-registered public client (`mcp-clients`, PKCE, `localhost` redirects) by default. CIMD is turned on in Keycloak only where an operator chooses (it's experimental). DCR isn't offered: it's deprecated, and anyone could register a client.
- **Permissions:** the same checks as REST (`registry.ALLOWED`): `read_agents` to list, `run` to call, `cancel` to cancel, and `see_all_runs` to see other people's runs. An API key limited to some agents lists and runs only those. Approving never happens over MCP (§5).

### 3. Discovery: one tool per runnable agent

`tools/list` returns, for the caller's tenant:
- **one tool per published agent with a stable release** the caller may run. Its name is the agent ID (`support-triage`); its title and description come from the spec's metadata; `inputSchema` is the contract's input; `outputSchema` its output;
- **annotations from the spec, not from the model:** `readOnlyHint` when the agent has no side effects; `destructiveHint` and `openWorldHint` when it does; and a line in the description naming who approves, if anyone ("A support lead approves before anything is sent");
- **four run tools** for the canonical operations by handle: `runs.get`, `runs.result`, `runs.cancel` and `runs.list` (`get_run`, `get_result`, `cancel_run` and `list_runs`). `resume_run` isn't a tool (§5). *Amended in #188:* the names have a dot because an agent ID can't, so no agent can take or shadow one; `get_run` is a valid agent ID;
- **in a deterministic order** (agents by ID, then platform tools), with `cacheScope: "private"` (the caller's own) and `ttlMs: 60000`, so a newly published agent appears within a minute.

A canary release is used as REST uses it: the release picks the version. A caller can't pick a version over MCP (review question 3).

### 4. Calling an agent: fast answers inline, long runs by handle

`tools/call` on an agent tool admits a run (`create_run`, with the usual validation, budget and rate limits), then:
- **if it finishes within the synchronous budget** (default 20 s, `MCP_SYNC_SECONDS`), returns its result as `structuredContent`, matching `outputSchema`, with the same JSON as text for clients that don't read structured content;
- *Amended in #189:* **every non-error answer is one envelope**, `{run, status, output | waiting_on, check_with}`, and that envelope is the tool's `outputSchema`, with the agent's contract output as its `output`. A client rejects a successful result that doesn't match the declared schema (the Python SDK raises), so a handle couldn't be returned under the agent's own output schema;
- **otherwise, if the client negotiated `io.modelcontextprotocol/tasks`,** returns a task whose ID is the run's handle. `tasks/get` maps to `get_run`, the task's result to `get_result`, cancelling to `cancel_run`. We implement the extension with the SDK's `MethodBinding`s;
  - *Amended in #190:* in the extension's 2026-07-28 schema, a finished task's result comes inside `tasks/get` (there's no `tasks/result`): `completed` carries what the call would have returned, including a failed run's error result. A cancelled run is a `cancelled` task. A run waiting for approval is `working`, saying on whom, never `input_required`, and `tasks/update` is acknowledged and changes nothing (§5). The methods are registered with the low-level server's `add_request_handler`; `server/discover` advertises the extension.
- **otherwise,** returns at once a **server-minted handle** (`{"run": "<handle>", "status": "running", "check_with": "runs.get"}`), which the model passes to `runs.get` and `runs.result`. The handle is the run's ID: authorization is checked on every use, as in REST, so knowing a handle grants nothing.
- **Idempotency:** a client retrying the same call mustn't start a second run. The idempotency key is `_meta["io.sarathi/idempotency-key"]` when the client sends one. Admission already dedupes keys per principal.
  - *Amended in #189:* **no key is derived when none is sent.** A run's ID comes from its key for good, and clients restart JSON-RPC request IDs, so a hash including the request ID would hand a new call, with the same arguments, someone's earlier run: an answer weeks old, or an action silently not taken. Without a key, a transport retry can start a second run; for an agent with side effects, a person still approves each one.
- **Agent output is data.** A calling model reads it as a tool result, which is what MCP intends; the platform adds nothing to it, so a document an agent summarised can't add instructions of ours.

- *Amended in #192:* **`runs.result` waits for an unfinished run**, up to the call's budget, and unfinished answers point to it (`check_with: runs.result`). Live, Claude Code couldn't wait between checks: it asked `runs.get` ten times in seconds and gave up on a run that took 86. `runs.get` still answers at once.
- *Amended in #192:* **DNS rebinding:** `/mcp` refuses a `Host` it doesn't serve (421) and a browser `Origin` it doesn't allow (403), first (MCP: servers MUST validate `Origin`). It serves its URL's own host and origin, any port on loopback when served there, and `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS`. A refusal names the request's id. `docs/evals/mcp-conformance.md` has what the suite found.

### 5. Approvals stay with people

- A run that pauses for approval reports `status: "waiting"`, with **who approves and where**: "waiting for a support_lead to approve in the approvals inbox". The MCP client can't approve or reject. That's a person's decision in the inbox (ADR 0013 §7), and a model calling a tool must not be able to approve its own action.
- Multi-round-trip `input_required` isn't used for approvals for the same reason. A spec's `wait` signals, meant for systems, stay on REST (`/signals`) for now (review question 2).

### 6. Errors

- **Protocol problems** (bad JSON-RPC, unknown tool, wrong version) are JSON-RPC errors.
- **Problems with a call** are tool results with `isError: true` and the canonical error (`code`, `message`, as in REST): invalid input with the schema path, `rate_limited` with its retry time, `budget_exhausted`, `not_authorized`, a failed or cancelled run with its reason. A model can read and act on these; a JSON-RPC error would end its turn.

### 7. Metering and observability

- **Each MCP request is a gateway request:** rate limits, the audit log and a trace span, with `mcp.method` and `mcp.name` taken from the `Mcp-Method` and `Mcp-Name` headers. Runs carry `channel: "mcp"`, so the runs list and traces show how a run started.
- **No extra cost:** listing and polling are free; a run is charged as any run is.

### 8. Tests

- **Contract tests** with the SDK's `Client` against the mounted endpoint: listing (order, schemas, annotations, tenant isolation), fast and slow calls with and without Tasks, idempotent retries, errors, waiting for approval, cancellation, and tokens with the wrong audience, tenant or role.
- **Conformance:** `@modelcontextprotocol/conformance` `0.2.0-alpha.12`'s 2026-07-28 server scenarios, run with `npx` against the local stack. We record which checks pass, and why any can't (for example, a scenario for a feature we don't serve). We pin the version; an alpha may change.
- **Live:** Claude Code connected to the local stack (`claude mcp add --transport http`), signing in through Keycloak, listing the tenant's agents, running one end to end, and one that waits for approval.
- **Mutation checks** on the guards: the audience check, the tenant from the token, idempotency, and that no tool approves.

## Consequences

- Any MCP client can use a tenant's agents as tools, with the tenant's own permissions, limits, approvals and costs. Nothing about an agent changes to make it callable.
- Long runs work with every client: with Tasks where a client supports it, and by handle everywhere else.
- Approvals never move to the caller. A client sees what it's waiting for, but only a person can decide.
- We implement the Tasks extension ourselves until the SDK ships it, and pin an alpha conformance suite. Both are small and replaceable.
- Clients need a Keycloak sign-in or an API key. CIMD, for clients with no pre-registration, is an operator's choice while it's experimental in Keycloak.

## Rejected alternatives

- **A separate MCP service.** It would duplicate identity, rate limits and admission, or call REST and add a hop. Mounted in the gateway, it shares them.
- **Keeping runs in MCP sessions.** 2026-07-28 removed sessions, and the guide forbids depending on them.
- **One generic `run_agent(agent_id, input)` tool.** A calling model would see no schema for each agent's input, and couldn't tell which agents change things. One tool per agent gives each its schema and annotations.
- **Approving through MCP** (a tool, or `input_required`). The caller would often be the model whose action needs approval.
- **Dynamic Client Registration.** Deprecated in 2026-07-28, and it lets anyone register a client.

## Review questions

Accepted as proposed on 2026-11-23: every question takes the proposed answer.

1. **Older clients:** serve only 2026-07-28 (proposed), or also 2025-11-25 with sessions, for clients not yet updated? The SDK serves both from one URL; it's about a day more, plus tests.
2. **Signals over MCP:** keep a spec's `wait` signals on REST only (proposed), or add a `send_signal` tool for system callers?
3. **Versions:** use the release's version (proposed), or let a caller pin one, as `?version=` does on REST?
4. **The synchronous budget:** 20 s (proposed)? Long enough for most model steps on a hosted model; agents on the local CPU model will usually go by handle.
5. **Issues:** six, in this order: (a) the endpoint, identity and protected-resource metadata; (b) discovery; (c) calls, idempotency and errors; (d) long runs: handles and the Tasks extension; (e) metering, traces and the `channel`; (f) conformance and a live check with Claude Code, plus the walkthrough. About 5–6 days in all.
