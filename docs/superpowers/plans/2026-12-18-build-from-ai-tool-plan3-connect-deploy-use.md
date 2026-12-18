# Build from your own AI tool — Plan 3: connect, deploy and use

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A token can deploy and pause agents, ask for app connections, request a use token for a
backend, and let a firm's own app approve an AI employee's actions; a use token calls a deployed
agent or an AI employee at its usual address; and plan 2's leftovers are closed.

**Architecture:** Deploy, connection, autonomy and use-token calls reuse plan 2's confirmation
requests (`public_api/requests.py`). A connection request is completed by the signed-in owner on the
Connections page, which then answers the request with the new connection's id, so no secret ever
passes through a token. Use tokens are ordinary personal tokens (`use` only, one agent) made by an
executor and shown once to the token that asked. The agent proxy and the employee address accept a
`use` token by checking it in Zerolag and forwarding with the agent's own key, which Zerolag now keeps
sealed. In-app approvals add a token decision path for AI employee tasks the token started, limited by
a fingerprint and by risk.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (read
`apps/studio/AGENTS.md` first).

**Spec:** `docs/superpowers/specs/2026-12-17-zerolag-build-from-your-ai-tool-design.md`
(sections 1 use tokens and tokens on addresses, 2 deploy/admin calls, 4 requests for deploy, autonomy
and use tokens, 4a approvals in the integrated app, 6 connecting company systems).
Builds on plans 1 and 2 (merged). Branch from `main`; merge `main` into the branch regularly.

## Global Constraints

- Plans 1–2 Global Constraints still bind (plain sentences, commit before response, untrusted
  wrapping, reach, no secrets in responses, no new dependency, lines ≤ 100 columns).
- Secrets never pass through a token: no `/v1` or `/mcp` call accepts or returns an app key, a
  password or an agent key. A use token's plaintext is the one exception: shown once, only to the
  requesting token, only after the owner approves.
- With `confirm_risky` on, these are requests: deploy, redeploy, undeploy; raising autonomy
  (`mode: "earned"`). A use token and any connection request are always requests. Pause, resume and
  lowering autonomy (`suggest`, `off`) are direct.
- Hosted Zerolag still refuses private addresses for custom apps (unchanged); docs say so.
- In-app approvals: only a token with `approve` (which requires `use`), only for approval cards of AI
  employee tasks that token started; the decision must carry the card's fingerprint; never edits,
  never "always allow"; `pay` and `delete` items, browser items, and an action this agent has never
  had approved before stay Studio-only; the approver's name is recorded; the Studio can still answer
  the same card (first answer wins).
- Permissions offered in the Studio after this plan: `read`, `read:sensitive`, `use`, `approve`,
  `delegate`, `build`, `deploy`, `admin`.
- Migrations: next free numbers after `main`'s newest (`main`'s 0059 is skills; 0060 deploy_event_token in Task 1; then 0061–0063).
- Changes to the builder's tools (Task 6) need the builder evals (`--no-cache` not required; compare
  with `services/zerolag/evals/BASELINE.md`).
- `scripts/check` passes at the end of every task that touches code.

## Review Focus

1. A use token for agent A is refused on agent B's address and on every `/v1` build or deploy call —
   test in Task 3.
2. A deployed agent redeployed with a new key still accepts use tokens (the sealed key follows the
   rotation) — test in Task 3.
3. A firm's app approves a card whose arguments changed after it fetched them: refused, nothing runs —
   test in Task 5.
4. A connection request completed with a connection of a different app, or another owner's, is
   refused — test in Task 4.
5. Revoking a build token leaves the use tokens it requested working (they may serve production) and
   the token page lists them — test in Task 2.

---

### Task 1: Deploy, undeploy, pause and resume

**Files:**
- Create: `services/zerolag/zerolag/public_api/routes_deploy.py`
- Modify: `services/zerolag/zerolag/outside/permissions.py` (`OFFERED` gains `deploy`)
- Modify: `services/zerolag/zerolag/outside/account_mcp.py` (tools)
- Test: `services/zerolag/tests/test_public_api_deploy.py`

**Interfaces:**
- Consumes: `runtime/deploy.py` `_start_deploy(app, project_id, rotate_key, rotate_secret=False,
  build_id=None, actor="owner", rollback=False)`, `_exclusive`, `_undeploy`, `_view_of`;
  `employees/routes._set_status` logic (pause/resume by `Employee.id`); plan 2 `requests`,
  `core.Requested`, `core.agent`.
- Produces (permission `deploy`):

  | Call | Path | Request when (confirmations on) |
  |---|---|---|
  | `get_deployment` | `GET /v1/agents/{id}/deployment` → `{status, endpoints, deployed_at, version, error}` (never a key) | never (read) |
  | `deploy_agent` | `POST /v1/agents/{id}/deploy` → 202 `{status}` | always |
  | `undeploy_agent` | `POST /v1/agents/{id}/undeploy` | always |
  | `pause_employee` | `POST /v1/agents/{id}/pause` | never |
  | `resume_employee` | `POST /v1/agents/{id}/resume` | never |

  - Deploy never rotates the agent key and never returns one (a first deploy's key is kept sealed by
    Task 3; backends use use tokens). Pin `{"version": <current version>}` (stale if it changed);
    summary `"Deploy {name} version {n}"` / `"Take {name} offline"`.
  - `get_deployment` is permission `read` (it names no secret).
  - Pause/resume on an agent that isn't an AI employee → 409 plain sentence.
  - MCP tools of the same names.

- [ ] **Step 1: Write the failing tests:** each call's fields; deploy and undeploy become requests
  with confirmations on and run at once with them off (fake target); approving deploys the pinned
  version, a newer version first → stale; no response contains `zla_`; pause/resume direct; `deploy`
  needed; reach 404; `deploy` offered on token create.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** focused files → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): deploy and pause agents from a token`.

### Task 2: Use tokens for backends

**Files:**
- Create: `services/zerolag/migrations/versions/0061_use_tokens.py`
- Modify: `services/zerolag/zerolag/outside/models.py` (`PersonalToken.requested_by_id`)
- Modify: `services/zerolag/zerolag/outside/tokens.py` (`create_use_token`)
- Modify: `services/zerolag/zerolag/public_api/routes_deploy.py`
- Modify: `services/zerolag/zerolag/public_api/requests.py` (result shown once)
- Modify: `services/zerolag/zerolag/outside/token_routes.py` (list shows requested use tokens)
- Test: `services/zerolag/tests/test_use_tokens.py`

**Interfaces:**
- Produces:
  - `PersonalToken.requested_by_id: str | None` (FK `personal_tokens.id`, SET NULL) — the build token
    that asked for this use token.
  - `tokens.create_use_token(db, owner_id, *, project_id, name, daily_cap_usd, expires_at,
    requested_by_id) -> tuple[PersonalToken, str]` — permissions `["use"]`, `project_ids=[project_id]`,
    cap at most the requesting token's cap, expiry at most a year.
  - `request_use_token` (`deploy`): `POST /v1/agents/{id}/tokens/requests` `{"name": str,
    "expires_in_days"?: 30|90|365, "daily_cap_usd"?: number}` → always a request (even with
    confirmations off). Summary `"A token for {integration name} to use {agent}"`.
  - On approval the executor makes the token and stores the plaintext sealed in the request's
    `result_json` as `{"token": <sealed>}`. `GET /v1/requests/{id}` by the requesting token returns
    `result: {"token": "zlp_…"}` once, then clears it (`result: {"token_shown": true}`); the owner's
    view never shows it.
  - `GET /api/personal-tokens` rows gain `requested_by: name | null`; revoking a build token does not
    revoke the use tokens it requested.

- [ ] **Step 1: Write the failing tests:** request → owner approves → the requesting token reads the
  plaintext once, then never again; another token can't read it; the owner list never shows it; the
  new token has exactly `["use"]` and the one agent; cap and expiry bounds; revoking the build token
  leaves the use token live; with confirmations off it is still a request.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement** (migration 0061 adds the column).
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): use tokens for backends, shown once after the owner approves`.

### Task 3: Use tokens on agent and employee addresses

**Files:**
- Create: `services/zerolag/migrations/versions/0062_agent_key_sealed.py`
- Modify: `services/zerolag/zerolag/runtime/models.py` (`AgentRuntime.agent_key_sealed`)
- Modify: `services/zerolag/zerolag/runtime/deploy.py` (`_prepare` seals the key it makes or keeps)
- Modify: `services/zerolag/zerolag/runtime/proxy.py` (accept a use token)
- Modify: `services/zerolag/zerolag/outside/routes.py`, `outside/guard.py`, `outside/keys.py`
- Test: `services/zerolag/tests/test_use_token_addresses.py`

**Interfaces:**
- Produces:
  - `AgentRuntime.agent_key_sealed: str | None` — Fernet-sealed `zla_` key (`assistant/runtime.seal`),
    written whenever `_prepare` makes or reuses a key; cleared on undeploy. Deployments made before
    this plan have none until their next deploy; a use token on such an agent answers 409 "Redeploy
    this agent once so tokens can call it."
  - Agent proxy: a `Bearer zlp_…` that authenticates, has `use`, and reaches the agent's project → the
    proxy replaces `Authorization` with `Bearer <unsealed zla_ key>` before forwarding; anything else
    with `zlp_` → 401 `BAD_TOKEN`; `zla_` keys unchanged. The token's minute limit and audit
    (`call="use_agent"`) apply.
  - Employee address (`/employees/<slug>/…` REST, MCP, A2A): a `zlp_` token with `use` reaching the
    employee is accepted as the caller (tasks get `token_id`, as `/mcp` tasks do); outside access
    must be on (else 404 as today). `zle_` keys unchanged.

- [ ] **Step 1: Write the failing tests:** a use token calls a deployed agent (fake target sees the
  real key, never the token); wrong agent → 401; `read`-only token → 401; a pre-plan deployment → 409
  sentence; rotate keeps working; undeploy clears the sealed key; employee REST/MCP accept the token
  and the task carries `token_id`; employee with outside access off → 404; audit rows written.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement** (migration 0062).
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(runtime): use tokens call agents and AI employees at their addresses`.

### Task 4: Connection requests and autonomy

**Files:**
- Create: `services/zerolag/zerolag/public_api/routes_admin.py`
- Modify: `services/zerolag/zerolag/outside/permissions.py` (`OFFERED` gains `admin`)
- Modify: `services/zerolag/zerolag/outside/request_routes.py` (decision may carry `connection_id`)
- Modify: `services/zerolag/zerolag/outside/account_mcp.py`
- Test: `services/zerolag/tests/test_public_api_admin.py`

**Interfaces:**
- Produces (permission `admin`):
  - `request_connection`: `POST /v1/agents/{id}/connections/requests` `{"app": slug}` (catalogue) or
    `{"kind": "http"|"mcp", "label": str, "address": url}` (custom; no key field — a body with
    `secret`, `key`, `auth` or `token` fields → 422 "Keys are entered in Zerolag, never sent here.")
    → always a request; response includes `"link": "<studio>/connections?request=<id>"`. Summary
    `"Connect Gmail for {agent}"` / `"Add {label} for {agent}"`. The address is checked as public
    (custom.py's check) before the request is made.
  - Completion: the owner's `POST /api/token-requests/{id}/decision` accepts `{"approve": true,
    "connection_id": "con_…"}` for a connection request; the executor checks the connection is the
    owner's, active, and matches (catalogue: same app; custom: same kind and label slug), then returns
    `{"connection": {"id", "app", "name"}}`; anything else → `failed` with a plain sentence.
  - `set_autonomy`: `PUT /v1/agents/{id}/autonomy` `{"mode": "earned"|"suggest"|"off"}` — `earned` is
    a request with confirmations on (summary `"Let {name} release improvements by itself"`, pin the
    current mode); `suggest`/`off` direct. Reuses `autonomy/routes.put_autonomy` logic.
  - Apps an agent may use are still changed only through its plan (plan 2's risk check); no
    `PUT …/apps` call.
  - MCP tools of the same names.

- [ ] **Step 1: Write the failing tests:** a catalogue and a custom request; a key field refused; a
  private address refused; completing with a matching connection approves; with another app's,
  another owner's or a pending connection → failed; the token sees the connection in `GET
  /v1/connections` afterwards; autonomy raise → request, lower → direct; `admin` needed.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): connection requests and autonomy from a token`.

### Task 5: Approvals in the integrated app

**Files:**
- Create: `services/zerolag/migrations/versions/0063_approval_decided_via.py`
- Create: `services/zerolag/zerolag/public_api/routes_approve.py`
- Modify: `services/zerolag/zerolag/connections/models.py` (`Approval.decided_via`)
- Modify: `services/zerolag/zerolag/connections/approvals.py` (fingerprint; token decision rules)
- Modify: `services/zerolag/zerolag/outside/tasks.py` (task view shows answerable cards)
- Modify: `services/zerolag/zerolag/outside/permissions.py` (`OFFERED` gains `approve`)
- Test: `services/zerolag/tests/test_in_app_approvals.py`

**Interfaces:**
- Produces:
  - `approvals.fingerprint(approval) -> str` — sha256 over the items' `(id, app, action,
    args_sha256)` in position order.
  - `approvals.token_may_decide(db, approval, token) -> str | None` — None when allowed, else the
    reason sentence: not `approve`; not a job of a task this token started; any item `pay`/`delete`,
    a browser item, or an app action this agent has never had approved → `"This one is answered in
    Zerolag."`.
  - `Approval.decided_via: str | None` (e.g. `"Billing app · asha@firm.com"`), shown on the Approvals
    page and in Activity.
  - Task view (REST/MCP/`/v1`) for a waiting task the caller started gains `"approval": {"id",
    "title", "items": [{"id","app","action","risk","label","args": untrusted}], "fingerprint",
    "answerable": bool}`; the webhook on waiting carries the same.
  - `decide_approval` (`approve`): `POST /v1/approvals/{id}/decision` `{"approve": bool,
    "fingerprint": str, "approver": str (1–120 chars)}` — wrong fingerprint → 409 "This action
    changed. Show it again before deciding."; refusals as above; then the same `approvals.decide`
    the Studio uses (no edits, no always_allow), recording `decided_via = "{token name} · {approver}"`.
    The employee task also accepts it at `/employees/<slug>/v1/approvals/{id}/decision` for a use
    token with `approve`.
  - MCP tool `decide_approval`.

- [ ] **Step 1: Write the failing tests:** a task started by the token waits on a send → the view shows
  the card with fingerprint and `answerable: true`; deciding with the right fingerprint approves and the
  task resumes; a changed fingerprint → 409; a `pay` item, a browser item, a never-approved action, or
  another token's task → refused; no `approve` → 403; the Studio decision still works; first answer
  wins; `decided_via` recorded; a declined card counts as a decline in Level 8 signals as today.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement** (migration 0063).
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): the firm's app answers its own AI employee's approvals`.

### Task 6: Plan 2's leftovers — reach in the builder and token attribution

**Files:**
- Modify: `services/zerolag/zerolag/builder/tools.py` (`dispatch`, `list_agents`)
- Modify: `services/zerolag/zerolag/builder/loop.py` (pass the token's reach to `dispatch`)
- Modify: `services/zerolag/zerolag/teams/drafts.py`, `teams/build.py` (`usable_agents`, `check_team`)
- Modify: `services/zerolag/zerolag/public_api/routes_build.py`, `routes_change.py` (direct paths
  record "token")
- Modify: `services/zerolag/zerolag/runtime/preview.py` (doc note only, see below)
- Test: `services/zerolag/tests/test_builder_token_reach.py`

**Interfaces:**
- Produces:
  - `dispatch(name, data, *, db, project, app, collaborator=False, reach: set[str] | None = None)`;
    `usable_agents(db, owner_id, lead_project_id, reach=None)`; `check_team(..., reach=None)` — with
    `reach` set, only those agents are listed, reusable or accepted in a team; drafted members a token's
    turn creates join the token's reach (`tokens.add_agent`).
  - A token's direct team approval and direct keep/revert (confirmations off) record actor `"token"` on
    member versions and AgentChange rows (plan 2 recorded `"owner"`).
  - Shared previews: documented, not changed — a preview session is charged to whoever started it.
- Builder evals: run `cd services/zerolag && uv run python -m zerolag.evals.run` and compare with
  `BASELINE.md` (the prompt doesn't change, but the tool's behaviour does).

- [ ] **Step 1: Write the failing tests:** a limited token's turn lists only agents in reach; a team
  naming an out-of-reach agent is refused at approval; drafted members join reach; direct team
  approval and direct keep/revert record `"token"`; the Studio's own turn still lists all agents.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass; builder evals → at baseline.
- [ ] **Step 5: Commit** `fix(builder): a token's turns see only its reach; its direct work is its own`.

### Task 7: The Studio

**Files:**
- Modify: `apps/studio/components/studio/connections/connections-page.tsx`, `custom-dialog.tsx`,
  `apps/studio/lib/connections.ts`, `apps/studio/lib/token-requests.ts`
- Modify: `apps/studio/lib/personal-tokens.ts`, `components/studio/settings/personal-access.tsx`
- Modify: the approval card component (show `decided_via`)
- Test: `apps/studio/tests/connections-request.test.tsx`, `apps/studio/tests/personal-access.test.tsx`

**Interfaces:**
- Produces:
  - `/connections?request=<id>`: loads the request; shows "{token} asks to connect {app} for
    {agent}" with Connect (catalogue: starts the usual Composio connect; on return with
    `?connected=`, answers the request with the new connection's id) or the custom dialog prefilled
    with kind, label and address (the person types the key); Decline answers the request with
    `approve: false`. A stale or decided request shows its state and no buttons.
  - The "From your AI tools" card for a connection request links to that page instead of Approve.
  - Token page offers `approve` ("Approve in your app — answer this AI employee's approvals from the
    app that started the task. Paying, deleting and new kinds of actions still come here."),
    `deploy` ("Deploy — deploy, take offline, pause and resume. Deploying waits for you."), `admin`
    ("Admin — ask to connect apps and change autonomy. Connections always wait for you."); a token
    row shows "Requested by {name}" for use tokens.
  - An approval decided in an app shows "Approved in {decided_via}".

- [ ] **Step 1: Write the failing tests:** the request page renders both kinds, prefills the custom
  dialog without any key value, answers with the connection id after connecting, and declines; the
  token page offers the three permissions with their descriptions and shows "Requested by"; the
  approval card shows `decided_via`.
- [ ] **Step 2: Run to fail.** `PATH=/opt/homebrew/opt/node@24/bin:$PATH scripts/check ui` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/check ui` → PASS.
- [ ] **Step 5: Commit** `feat(studio): connection requests, deploy and approve permissions`.

### Task 8: Docs and the full check

**Files:**
- Modify: `docs/guide.md` (deploy, use tokens for backends with a short curl example for a deployed
  agent and an AI employee task, connection requests and the private-address limit, in-app approvals
  with what stays in Zerolag), `CLAUDE.md` (the `public_api/` row, briefly),
  `docs/agent-builder-capability-levels.md` (plan 3 built)

- [ ] **Step 1: Write the doc changes.**
- [ ] **Step 2: Run** `scripts/check` → all green.
- [ ] **Step 3: Commit** `docs: connecting, deploying and using agents from your AI tool`.
