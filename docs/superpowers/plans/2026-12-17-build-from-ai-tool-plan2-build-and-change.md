# Build from your own AI tool — Plan 2: build and change

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A token with `build` starts agents, talks to the builder, approves plans, runs tests, gives
feedback, runs and keeps improvements, reverts and previews through `/v1` and `/mcp`; anything that
changes what is live becomes a confirmation request the owner answers on the Approvals page.

**Architecture:** Builder turns gain a background path (a `builder_turns` row plus a detached task
running the existing `run_turn`, with a stale-turn sweep), used only by `/v1`; the Studio keeps its
in-request turn and the per-project lock keeps the two from overlapping. Confirmation requests are a
`token_requests` table with a registry of executors, one per call kind: a `/v1` handler either runs
the Studio's own function as the owner or raises `core.Requested`, which answers 202 and audits
`requested`. The owner decides in the Studio; approving runs the executor as the owner, refusing a
request whose agent has moved on.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, asyncio; Next.js Studio (read
`apps/studio/AGENTS.md` first).

**Spec:** `docs/superpowers/specs/2026-12-17-zerolag-build-from-your-ai-tool-design.md`
(phase 2: sections 1 `build`, 2 build calls, 3 tools, 4 confirmation requests, 5 revoke).
Builds on plan 1 (`docs/superpowers/plans/2026-12-17-build-from-ai-tool-plan1-tokens-read-api.md`,
branch `feat/ai-tool-plan1`, PR #298). Execute only after plan 1 is merged; branch from `main`.

## Global Constraints

- Everything from plan 1's Global Constraints still binds (plain sentences, commit before response,
  untrusted wrapping, reach, no secrets, no new dependency, lines ≤ 100 columns).
- All building goes through the builder; the tool never uploads agent code.
- Building a draft, testing and previewing never need a request: nothing live changes.
- With `confirm_risky` on, these become requests: approving a plan for an AI employee (it goes live
  at once); approving any plan that adds an app action that changes things (risk `write`, `send`,
  `delete`, `pay` per `connections/risk.py`) or browser tools; keeping an improvement or reverting
  when that redeploys a deployed, running agent or changes a live AI employee; changing a live
  AI employee's "Can ask" list.
- A request records token, call, agent, the version it acts on, a plain summary and the time; it
  expires after 7 days; only the signed-in owner answers it; a request whose agent moved on is
  shown out of date and can only be declined.
- With `confirm_risky` off (an explicit choice with a warning), these calls run at once.
- A token can never answer a request; tokens never make tokens in this plan.
- Background builder turns and Studio turns never run at once on one agent; the second gets
  "The builder is busy with this agent."
- Builder turns through a token: at most 10 an hour per token (`TURNS_PER_HOUR = 10`).
- Spend from builder turns and builds started through a token counts against the token's cap
  (plan 1's `personal_token_id` path).
- Long work answers `202` with an id; `Idempotency-Key` on `POST /v1/agents` and
  `POST …/messages` returns the same work on a retry (per token, 24 h).
- Text from agents' users, apps or the web stays wrapped as untrusted; the builder's own replies
  and plan are Zerolag's, returned plainly.
- Migrations: next free numbers after `main`'s newest (0055 and 0056 at writing).
- Studio copy: "Zerolag"; "agent"/"AI employee" in the workspace; the Approvals section is titled
  "From your AI tools".
- `scripts/check` passes at the end of every task that touches code. The builder prompt does not
  change in this plan, so builder evals are not required; if a task changes the prompt, run them.

## Review Focus

1. A Studio message sent while a token's background turn runs (and the reverse) gets the busy
   sentence, never two turns at once — test in Task 1.
2. The API restarts mid-turn: the turn ends `failed` with a plain sentence and the agent is usable
   again — test in Task 1.
3. A request approved after the agent got a newer plan or version is refused as out of date and
   changes nothing — test in Task 3.
4. A plan for a chat agent that adds only read actions is approved at once; one that widens an
   AI employee's app to all actions (`actions: null`) counts as risky — test in Task 4.
5. Revoking a token declines its pending requests and cancels its queued turns; a running turn
   finishes but its plan is never approved by the token afterwards — test in Task 3.

---

### Task 1: Builder turns in the background

**Files:**
- Create: `services/zerolag/zerolag/builder/turns.py`
- Create: `services/zerolag/migrations/versions/0055_builder_turns.py`
- Modify: `services/zerolag/zerolag/builder/models.py` (`BuilderTurn`)
- Modify: `services/zerolag/zerolag/builder/loop.py` (`run_turn` gains `via: str | None = None`)
- Modify: `services/zerolag/zerolag/builder/tools.py` (`ui_message` carries `via` on the user message)
- Modify: the builder's model-token issue (`builder/client.py` or where the turn's token is made) and
  `generate/build.py` `start_build`: accept and pass `personal_token_id`
- Modify: `services/zerolag/zerolag/app.py` (startup recovery, the sweep tick)
- Test: `services/zerolag/tests/test_builder_turns.py`

**Interfaces:**
- Produces:
  - `BuilderTurn`: `id` (`new_id("btn")`), `project_id` (FK cascade), `owner_id`, `token_id`
    (FK `personal_tokens.id` SET NULL), `status` (`'queued'|'running'|'done'|'failed'`, check),
    `input_json` (sealed text), `idempotency_key: str | None` (unique with token_id),
    `messages_before: int`, `plan_before: int | None` (latest PrdVersion number at start),
    `error: str | None`, `created_at`, `started_at`, `ended_at`.
  - `turns.start(app, db, project, text: str, token: PersonalToken, idem: str | None) -> BuilderTurn`
    — refuses `OutsideRefused(409, BUSY)` when `turn_running(project.id)`, a build runs, or another
    turn of this project is queued/running; `OutsideRefused(429, TOO_MANY_TURNS)` past
    `TURNS_PER_HOUR`; returns the existing turn for a repeated idempotency key; commits the row,
    then `run_detached` the run.
  - The run: `run_turn(app, db, project, text, via=f"From outside · {token.name}",
    personal_token_id=token.id)`, then status `done`, or `failed` with the turn's error sentence.
  - `turns.view(db, turn) -> dict`: `{"id", "status", "reply": [assistant texts added after
    messages_before], "question": {"text", "options": [{"id","label"}], "allow_other"} | None,
    "plan_version": int | None (a newer PrdVersion than plan_before), "declined": bool (the reply
    starts the decline text), "error"}`.
  - `turns.sweep(app, now)` — a `running` turn older than 30 minutes, or any `queued`/`running`
    turn at startup, ends `failed` with `STOPPED`.
  - Sentences: `BUSY = "The builder is busy with this agent."`,
    `TOO_MANY_TURNS = "This token has used its 10 builder turns this hour. Try again later."`,
    `STOPPED = "The builder stopped before it finished. Send the message again."`
  - `run_turn(..., via: str | None = None, personal_token_id: str | None = None)`; the user's UI
    message gets `"via": via` when given (the Studio shows it as the author line); the model's input
    is unchanged.
  - `start_build(..., personal_token_id: str | None = None)` — its model tokens carry it.

- [ ] **Step 1: Write the failing tests:** `test_turn_runs_in_background_and_reports` (a fake
  model replies with a question → view has `question`; another with `submit_prd` → `plan_version`);
  `test_studio_and_token_turns_never_overlap` (lock held → 409 BUSY; and a running token turn makes
  `POST /api/projects/{id}/messages` answer 409); `test_restart_fails_running_turn`;
  `test_turns_per_hour`; `test_idempotency_returns_same_turn`; `test_turn_spend_counts_on_token`
  (the turn's model token has `personal_token_id`); `test_via_label_on_user_message`.
- [ ] **Step 2: Run to fail.** `uv run pytest tests/test_builder_turns.py -q` (on the test DB) → FAIL.
- [ ] **Step 3: Implement** model, migration, `turns.py`, the `via`/`personal_token_id` threading,
  startup recovery and the sweep (a minute tick, as `outside/tasks.py` does).
- [ ] **Step 4: Run** the new file plus `tests/test_builder_*.py` → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(builder): builder turns in the background for tokens`.

### Task 2: `/v1` start an agent and talk to its builder

**Files:**
- Create: `services/zerolag/zerolag/public_api/routes_build.py`
- Modify: `services/zerolag/zerolag/outside/permissions.py` (`OFFERED` gains `build`)
- Modify: `services/zerolag/zerolag/outside/tokens.py` (an agent a token starts joins its reach)
- Modify: `services/zerolag/zerolag/outside/account_mcp.py` (tools)
- Test: `services/zerolag/tests/test_public_api_build.py`

**Interfaces:**
- Consumes: Task 1 `turns.start`, `turns.view`; plan 1 `core.call`, `core.agent`.
- Produces (permission `build`):

  | Call | Path | Response |
  |---|---|---|
  | `start_agent` | `POST /v1/agents` `{"message": str}` | 202 `{"agent": {"id"}, "turn": <view>}` |
  | `send_builder_message` | `POST /v1/agents/{id}/messages` `{"message": str}` | 202 `<view>` |
  | `get_turn` | `GET /v1/agents/{id}/turns/{turn}` | `<view>` |

  - `start_agent` creates the project as the owner (the same `Project(...)` the Studio's
    `create_project` makes) and adds its id to the token's `project_ids` unless `all_agents`.
  - `message`: 1–8,000 characters (`BAD_MESSAGE = "The message must be text of 1 to 8,000
    characters."`). Body parsed inside the handler.
  - MCP tools with the same names; `TOOL_PERMISSIONS` maps them to `build`.

- [ ] **Step 1: Write the failing tests:** each call's happy path and exact fields; a `read`-only
  token gets 403 naming `build`; an agent out of reach 404; the started agent appears in the token's
  reach; MCP tools listed only with `build` and equal to `/v1`; a too-long message is 422.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** focused files → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): start agents and talk to the builder from a token`.

### Task 3: Confirmation requests

**Files:**
- Create: `services/zerolag/zerolag/public_api/requests.py`
- Create: `services/zerolag/migrations/versions/0056_token_requests.py`
- Modify: `services/zerolag/zerolag/outside/models.py` (`TokenRequest`)
- Modify: `services/zerolag/zerolag/public_api/core.py` (`Requested`)
- Modify: `services/zerolag/zerolag/outside/tokens.py` (`revoke`)
- Create: `services/zerolag/zerolag/public_api/routes_requests.py`
- Create: `services/zerolag/zerolag/outside/request_routes.py` (owner routes)
- Modify: `services/zerolag/zerolag/connections/approval_routes.py` (`count_pending` adds requests)
- Test: `services/zerolag/tests/test_token_requests.py`

**Interfaces:**
- Produces:
  - `TokenRequest`: `id` (`new_id("trq")`), `token_id` (FK SET NULL), `owner_id`, `project_id`
    (FK cascade), `call` (`String(60)`), `summary` (`String(200)`), `pin_json` (`{"plan": n}` or
    `{"version": n}` or `{"improvement": id}`), `payload_json` (the call's non-secret arguments),
    `status` (`'pending'|'approved'|'declined'|'expired'|'stale'|'failed'`), `result_json`,
    `error`, `created_at`, `decided_at`. Index `(owner_id, status, created_at)`.
  - `requests.EXECUTORS: dict[str, Executor]` with `Executor = Callable[[FastAPI, User, Project,
    dict], Awaitable[dict]]`; `requests.register(call: str, executor: Executor, is_stale:
    Callable[[AsyncSession, Project, dict], Awaitable[bool]])`.
  - `requests.create(db, token, call, project, summary, pin, payload) -> TokenRequest`.
  - `requests.decide(app, owner: User, request_id: str, approve: bool) -> TokenRequest` — locks the
    row; not pending → returned as is; older than 7 days → `expired`; `is_stale` → `stale`; decline
    → `declined`; approve → runs the executor as the owner: `approved` with `result_json`, or
    `failed` with the executor's plain sentence.
  - `core.Requested(request: TokenRequest)` exception: `core._run` answers `202 {"request":
    request_view(r)}` and audits outcome `requested`.
  - `request_view(r) -> {"id","call","agent": {"id","name"},"summary","status","created_at",
    "decided_at","result","error"}`.
  - `/v1` (permission `"any"`): `GET /v1/requests` (this token's, newest first, 50), `GET
    /v1/requests/{id}` — calls `list_requests`, `get_request`; MCP tools of the same names.
  - Owner routes (session only): `GET /api/token-requests?status=pending|all` → `{"requests":
    [request_view + "token": name, "stale": bool, "changes": [field names] | None]}`;
    `POST /api/token-requests/{id}/decision` `{"approve": bool}` → `request_view`.
  - `count_pending` returns `{"pending": approvals + pending token requests}`.
  - `revoke`: also declines the token's pending requests and fails its queued builder turns
    (`STOPPED`), in the same transaction.
  - Sentences: `OUT_OF_DATE = "This agent has changed since the request was made. Decline it and
    ask again."`, `NOT_FOUND = "That request wasn't found."`

- [ ] **Step 1: Write the failing tests:** create → owner lists it → approve runs a test executor
  as the owner; decline; stale refusal (`is_stale` true → status `stale`, executor not run); expiry
  after 7 days; a token can't decide (no `/v1` route exists; owner route refuses bearer tokens);
  another owner's request 404; `Requested` → 202 and an audit row `requested`; revoke declines
  pending requests and fails queued turns; the bell count includes pending requests.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** focused files → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): confirmation requests the owner answers in Zerolag`.

### Task 4: Plan approval and the risk check

**Files:**
- Create: `services/zerolag/zerolag/public_api/risk.py`
- Modify: `services/zerolag/zerolag/public_api/routes_build.py`
- Test: `services/zerolag/tests/test_public_api_approve.py`

**Interfaces:**
- Consumes: `builder.tools._plan_apps`, `_adds_owner_things`, `_employee_owner_change`;
  `connections.risk._from_name`; Task 3 `requests`.
- Produces:
  - `risk.risky_additions(previous: dict | None, latest: dict) -> list[str]` — plain phrases such as
    `"sends with Gmail"`, `"all Slack actions"`, `"the browser"`: actions added (or an app widened to
    `actions: null`) whose `_from_name` risk is not `read`, and browser tools added.
  - `approve_plan` (`build`): `POST /v1/agents/{id}/plan/approve` `{"model_tier"?: "small" |
    "standard"}`. A request when `confirm_risky` and (the agent is an AI employee, or
    `risky_additions` is non-empty); else it calls the Studio's `approve_project` with the owner's
    access and answers 200 `{"status": <project status>, "build": {"status"} | None}`.
  - Executor `approve_plan` registered with `is_stale`: the latest plan version ≠ the pinned one, or
    it is already approved. Summary: `"Put plan version {n} of {name} live"` for an employee,
    `"Approve plan version {n} of {name}: adds {phrases}"` otherwise.
  - The request's `changes` (owner list) is the plan version's `changed` field.
  - MCP tool `approve_plan`.

- [ ] **Step 1: Write the failing tests:** a chat agent plan with only read actions approves at once
  and starts a build; one adding a send action becomes a request; an employee plan is always a
  request with confirmations on and approves at once with them off; `actions: null` counts as risky;
  approving the request activates the employee; a newer plan before approval → stale; the tier
  override reaches `approve_project`.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): approve plans, with risky and live ones as requests`.

### Task 5: Tests, feedback and preview

**Files:**
- Create: `services/zerolag/zerolag/public_api/routes_try.py`
- Test: `services/zerolag/tests/test_public_api_try.py`

**Interfaces:**
- Consumes: `versions.routes.add_case`, `edit_case`, `start_run`, `get_run`;
  `feedback.routes.rate_run`; `runtime.preview` `start_preview`, `preview_run`, `preview_get_run`,
  `preview_conversation`, `preview_message`.
- Produces (permission `build`, all direct, no requests):

  | Call | Path |
  |---|---|
  | `add_test` | `POST /v1/agents/{id}/tests` `{"case": {...}}` → 201 `{"id"}` |
  | `edit_test` | `PUT /v1/agents/{id}/tests/{case}` |
  | `run_tests` | `POST /v1/agents/{id}/tests/runs` `{"version"?: n}` (default current) → 202 `{"id"}` |
  | `get_test_run` | `GET /v1/agents/{id}/tests/runs/{run}` → `{"id","status","passed","failed","cases": [{"id","passed","output": untrusted}]}` |
  | `give_feedback` | `POST /v1/agents/{id}/feedback` `{"run_id","rating","correction"?}` → 201 `{"id"}` (`from` is `test` for agents, `chat` for employees) |
  | `start_preview` | `POST /v1/agents/{id}/preview` → `{"status","expires_at"}` |
  | `preview_run` | `POST /v1/agents/{id}/preview/runs` `{"input"}` → output untrusted |
  | `preview_chat` | `POST /v1/agents/{id}/preview/messages` `{"conversation_id"?, "message"}` → `{"conversation_id","reply": untrusted}` |

  - MCP tools of the same names. Bodies parsed in the handler; Studio `HTTPException`s become plain
    sentences.

- [ ] **Step 1: Write the failing tests:** each call's happy path with exact fields (fake preview
  target as the existing preview tests use); outputs and replies wrapped untrusted; `build` needed;
  reach 404; a busy test slot → 409 sentence.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): tests, feedback and preview from a token`.

### Task 6: Improvements, revert and Can ask

**Files:**
- Create: `services/zerolag/zerolag/public_api/routes_change.py`
- Test: `services/zerolag/tests/test_public_api_change.py`

**Interfaces:**
- Consumes: `improve.routes.start_improvement`, `approve_improvement`, `discard_improvement`;
  `versions.routes.revert` / `versions.revert.revert_to`; `handoffs.members.set_can_ask` (via the
  owner route's logic); Task 3 `requests`.
- Produces (permission `build`):

  | Call | Path | Request when (confirmations on) |
  |---|---|---|
  | `start_improvement` | `POST /v1/agents/{id}/improvements` → 202 `{"id"}` | never |
  | `keep_improvement` | `POST /v1/agents/{id}/improvements/{i}/keep` `{"accept_warnings"?: bool}` | the agent is an AI employee, or deployed and running |
  | `discard_improvement` | `POST /v1/agents/{id}/improvements/{i}/discard` `{"reason"?}` | never |
  | `revert_version` | `POST /v1/agents/{id}/versions/revert` `{"version": n}` | the agent is an AI employee, or deployed and running |
  | `set_can_ask` | `PUT /v1/agents/{id}/can-ask` `{"member_ids": [...]}` | the AI employee is active |

  - Executors registered for the three request kinds; `is_stale`: the improvement isn't in review or
    its base isn't current (keep); the current version changed (revert); the Can ask list changed
    (can-ask). Summaries: `"Keep the improvement to {name}"`, `"Revert {name} to version {n}"`,
    `"Change who {name} can ask"`.
  - `member_ids` must all be in the token's reach (else 404 sentence).
  - MCP tools of the same names.

- [ ] **Step 1: Write the failing tests:** keep on an undeployed chat agent runs at once; keep on a
  deployed running agent or an employee is a request, and approving it releases; revert likewise;
  can-ask on an active employee is a request; a member outside reach is 404; stale cases refused.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; `scripts/check py` → pass.
- [ ] **Step 5: Commit** `feat(api): improvements, revert and Can ask from a token`.

### Task 7: The Studio — Approvals section and the token page

**Files:**
- Create: `apps/studio/lib/token-requests.ts`
- Create: `apps/studio/components/studio/approvals/token-requests.tsx`
- Modify: `apps/studio/app/(studio)/approvals/page.tsx`
- Modify: `apps/studio/lib/personal-tokens.ts`, `apps/studio/components/studio/settings/personal-access.tsx`
- Modify: the builder chat's message view (show `via` as the author line on a user message)
- Test: `apps/studio/tests/token-requests.test.tsx`, `apps/studio/tests/personal-access.test.tsx`

**Interfaces:**
- Consumes: Task 3 owner routes and shapes; Task 1 `via`.
- Produces:
  - `listTokenRequests(status)`, `decideTokenRequest(id, approve)`.
  - A "From your AI tools" section above the existing approval list, shown only when there are
    requests: each card shows the token's name, the summary, the agent, when, the plan's changed
    fields when present, "Out of date" with only Decline when `stale`, and Approve / Decline.
    After a decision the card shows its result or error sentence.
  - The token page offers `build` ("Build — start agents, talk to their builder, approve plans,
    run tests and improvements. Risky and live changes wait for you.") and makes "Confirm risky
    actions in Zerolag" a real checkbox, on by default; turning it off shows "Deploying, risky
    plans and changes to live AI employees will happen without asking you."
  - A user message with `via` shows "From outside · {token name}" as its author line.

- [ ] **Step 1: Write the failing tests:** the section renders a pending request with Approve and
  Decline, a stale one with only Decline, and nothing when empty; `decideTokenRequest` posts
  `{"approve": true}`; the token page offers `build` and the confirmation warning appears when
  unchecked; the `via` author line renders.
- [ ] **Step 2: Run to fail.** `PATH=/opt/homebrew/opt/node@24/bin:$PATH scripts/check ui` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/check ui` → PASS. Hand check on a local stack built from the branch:
  a `build` token starts an agent with curl, approves an employee plan, the request appears on
  Approvals, approving it activates the employee.
- [ ] **Step 5: Commit** `feat(studio): requests from your AI tools on the Approvals page`.

### Task 8: Docs and the full check

**Files:**
- Modify: `docs/guide.md` (the "Your own AI tools" section: build calls, requests, confirmations)
- Modify: `CLAUDE.md` (one line: requests and background builder turns)
- Modify: `docs/agent-builder-capability-levels.md` (the track's entry: plan 2 built)

- [ ] **Step 1: Write the doc changes.**
- [ ] **Step 2: Run** `scripts/check` → all green.
- [ ] **Step 3: Commit** `docs: building and changing agents from your AI tool`.
