# Outside access, plan 3: Zerolag's own MCP server with a personal token — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner's own AI tools (Claude Code, Cursor) reach Zerolag through one MCP server at
`/mcp`, with a personal token that expires: list the AI employees it may reach, hand any of them a
task, follow and cancel those tasks, and (switched on separately) ask Delegate and reply to its
questions. Plus the small fixes left from plans 1–2.

**Architecture:** A personal token (`zlp_…`) is a new kind of caller beside an employee key. Tasks
it starts are rows in the same `employee_tasks` table (now with either a key or a token, and no
employee for Delegate tasks), go through the same intake, queue, caps and trust rules, and run as
ordinary jobs on outside threads. Delegate's outside jobs run as the owner's Assistant identity on
an outside thread with `propose_employee` withheld, and their model tokens count toward the
agents' share of the daily cap. `/mcp` is a second shared MCP server behind a token guard built
from plan 2's `KeyGuard`.

**Tech Stack:** FastAPI/Starlette, `mcp` (`MCPServer`, stateless streamable HTTP), SQLAlchemy async,
Alembic, DBOS job runtime, pytest; Studio: Next.js, vitest. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-15-zerolag-outside-access-design.md` (Part C). Plans 1 and
2 (merged, `6a1950f`, `57b45ca`): `docs/superpowers/plans/2026-12-15-outside-access-plan1-employee-rest.md`,
`…-plan2-employee-mcp-a2a.md`. Rulings carried from plan 1: outside tasks get no memory and no
history; revoking cancels queued tasks; outside runs show in Work under "From outside".

## Global Constraints

- Token: `zlp_` + `secrets.token_urlsafe(32)`, stored only as `hash_token(...)`, shown once.
  Each token has a name (≤ 60), a scope (all employees, or a chosen list), a Delegate switch (off
  by default) and an expiry: 30 days, 90 days (default) or a date up to 1 year away; never none.
- An expired or revoked token is refused at once (401 "That token isn't valid."). Revoking
  cancels the token's queued tasks (like a revoked key); running tasks carry on.
- `/mcp` on the API host, `Authorization: Bearer zlp_…`, the same transport rules as plan 2's MCP
  (stateless, JSON responses, guard first on every method, 1 MB bodies, security + no-store
  headers). No REST or A2A at the account level.
- Limits per token: 60 requests a minute, 20 new tasks an hour (the same settings as keys).
- Tasks a token starts follow plan 1's caps (2 of 3 running slots, their own waiting caps), queue,
  24-hour expiry, approvals, and the outside trust rules (no memory block, no memory tools, no
  history search, never indexed for history).
- Delegate over a token: a job of kind `assistant` on a new outside thread, without
  `propose_employee`; `ask_person` ends the task `succeeded` with `question` set; `reply` continues
  on the same thread as a new task. Only the token that started a task may read, cancel or reply.
- Spend: every token-started job counts toward the agents' share of the daily cap.
- Labels: approval cards, Work and Delegate history say "From outside · <token name>".
- Copy: "AI employee", "Delegate", "personal token"; plain sentences; the Delegate switch warning
  is exactly: "Anything you could ask Delegate, this token can ask. Actions still wait for your approval."
- Writes committed before responses; errors never echo the token.

## Review Focus

1. **A token whose scope doesn't include an employee.** `ask_employee` for it gives the tool error
   "That AI employee wasn't found.", the same as a name that doesn't exist. Test in Task 5.
2. **A token without the Delegate switch.** `ask_delegate` and `reply` give "This token can't ask
   Delegate." and `tools/list` doesn't offer them. Test in Task 5.
3. **A token that expires while a task runs.** The next call is 401; the task carries on and still
   shows in the owner's Work and Delegate history. Test in Task 5.
4. **`reply` on a task that didn't end with a question, or one another token started.** Tool error
   "That task isn't waiting for a reply." / "There's no task with that id.". Test in Task 4.
5. **An employee key on `/mcp`, or a personal token on `/employees/<slug>/…`.** Both 401. Test in Task 5.

---

### Task 1: Small fixes left from plans 1–2

**Files:**
- Modify: `apps/studio/lib/employees.ts` (`REVOKE_NOTE`, `TURN_OFF_CONFIRM`), `README.md` (the outside-access text) — "waiting tasks" → "tasks still waiting to start"
- Modify: the code under test in `apps/studio/tests/employee-workspace.test.tsx` "puts the last run in words" (`whenWords` / `lastRunText` in `lib/employees.ts`): build the weekday, day and month from `Intl.DateTimeFormat(...).formatToParts` so the text is "Mon 7 Dec, 02:30" on every ICU build
- Create: `services/zerolag/tests/test_webhook_drift.py` — the signing functions in `zerolag/outside/webhooks.py` (`_key`, `sign`) and the template's (`templates/task/skeleton/app/webhooks.py`) have the same source text (compare with `inspect.getsource`, as `templates/test_vendored_tools.py` compares files)
- [ ] **Step 1:** Write the drift test and run the date test → the date test FAILS on this machine (as on `main`).
- [ ] **Step 2:** Make the three changes.
- [ ] **Step 3: Run** `NODE_OPTIONS=--experimental-require-module scripts/check` → fully green (no known failure left).
- [ ] **Step 4: Commit** `fix: honest waiting-task copy, a date format that doesn't depend on ICU, a webhook drift test`

---

### Task 2: Personal tokens and generalised tasks

**Files:**
- Create: `services/zerolag/migrations/versions/0043_personal_tokens.py` (down_revision `0042`)
- Create: `services/zerolag/zerolag/outside/tokens.py`, `services/zerolag/zerolag/outside/token_routes.py`
- Modify: `services/zerolag/zerolag/outside/models.py`, `services/zerolag/zerolag/app.py`, `services/zerolag/tests/test_route_sweep.py`, `services/zerolag/tests/test_migrations.py`
- Test: `services/zerolag/tests/test_personal_tokens.py`

**Interfaces:**
- Produces (models):
  - `PersonalToken`: `id` (`new_id("ptk")`), `owner_id` FK cascade, `name`, `token_hash` unique,
    `all_employees: bool`, `employee_ids: list[str]` (JSON, employee ids), `delegate: bool`,
    `created_at`, `expires_at` (not null), `last_used_at`, `revoked_at`.
  - `EmployeeTask`: `key_id` nullable; new `token_id` nullable FK `personal_tokens.id` cascade;
    `employee_id` nullable (null = a Delegate task); check constraint: exactly one of `key_id`,
    `token_id`; `employee_id` may be null only with `token_id`; new sealed `question_json` nullable;
    unique `(token_id, idempotency_key)` beside the key one.
- Produces (`outside/tokens.py`):
  - `TOKEN_PREFIX = "zlp_"`, `BAD_TOKEN = "That token isn't valid."`, `MAX_EXPIRY_DAYS = 365`
  - `async def create(db, owner_id, *, name, all_employees: bool, employee_ids: list[str], delegate: bool, expires_at: datetime) -> tuple[PersonalToken, str]`
    — employee ids must be the owner's employees; expiry in the future and ≤ 1 year.
  - `async def revoke(db, settings, owner_id, token_id) -> None` — sets `revoked_at` and cancels the
    token's queued tasks (`tasks.cancel_queued`, as `keys.revoke_key` does).
  - `async def authenticate(db, bearer: str | None, now: datetime) -> PersonalToken` — raises
    `OutsideRefused(401, BAD_TOKEN)` for missing, unknown, revoked or expired; `last_used_at` at
    most once a minute.
  - `async def reachable(db, token) -> list[Employee]` — the owner's employees in the token's
    scope (all, or its list), active or paused. A token doesn't need the employee's Outside access
    switch: it is the owner's own; keys and the per-employee addresses still do.
- Owner routes (session only, `session_only` as plan 1), `/api/personal-tokens`: `GET` (list, no
  hashes), `POST {name, all_employees, employee_ids, delegate, expires_in_days?: 30|90, expires_at?}`
  → `{token: {...}, plaintext}`, `DELETE /{id}`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_a_token_is_shown_once_stored_hashed_and_expires(client): ...
async def test_expiry_must_be_future_and_within_a_year(client): ...
async def test_scope_takes_only_the_owners_employees(client, two_owners): ...
async def test_an_expired_or_revoked_token_is_refused(app): ...
async def test_revoking_cancels_queued_tasks(app, running): ...
async def test_a_task_row_needs_exactly_one_of_key_or_token(app): ...
async def test_another_owner_gets_404_on_every_token_route(client): ...  # route sweep isolation too
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement**, including the migration (up, down, up) and the
  sweep's isolation cases. Existing outside tests must pass unchanged.
- [ ] **Step 4: Run** `tests/test_personal_tokens.py tests/test_outside_*.py tests/test_route_sweep.py tests/test_migrations.py` → PASS.
- [ ] **Step 5: Commit** `feat(outside): personal tokens`

---

### Task 3: Delegate's outside jobs

**Files:**
- Modify: `services/zerolag/zerolag/assistant/runtime.py` (`start_job`, the model-token purpose), `services/zerolag/zerolag/assistant/tools.py` (`build`), `services/zerolag/zerolag/proxy/tokens.py` (purposes)
- Test: `services/zerolag/tests/test_assistant_jobs.py`, `services/zerolag/tests/test_outside_delegate.py`

**Interfaces:**
- Produces:
  - `start_job(..., outside=True, agent_id=None)` is allowed: a Delegate job on an outside thread
    whose `agent_id` is null. The outside caps count it under the owner's Assistant identity
    (`ensure_identity(...).agent_id`), like an employee's.
  - Model tokens for outside Assistant jobs use a new purpose `"assistant_outside"`, in
    `AGENT_PURPOSES` and `SHARE_PURPOSES`. Every place that checks `purpose == "assistant"` treats
    it the same way except the share (grep `"assistant"` in `proxy/`, `tools/`, `connections/`).
  - `tools.build`: on an outside thread, `propose_employee` is not offered. Memory is already
    withheld on outside threads (plan 1).

- [ ] **Step 1: Write the failing tests**

```python
async def test_a_delegate_job_can_run_on_an_outside_thread(running): ...
async def test_outside_delegate_jobs_share_the_outside_running_cap(running): ...
async def test_outside_delegate_spend_counts_toward_the_agents_share(running): ...
async def test_outside_delegate_has_no_propose_employee_and_no_memory(running): ...
async def test_a_chat_delegate_job_is_unchanged(running): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** this file plus `test_assistant_*.py`, `test_limits.py`, `test_gateway_path.py` → PASS.
- [ ] **Step 5: Commit** `feat(jobs): Delegate can run outside tasks, counted in the agents' share`

---

### Task 4: Tasks for tokens: employees, Delegate, questions and replies

**Files:**
- Modify: `services/zerolag/zerolag/outside/intake.py`, `services/zerolag/zerolag/outside/tasks.py`
- Test: `services/zerolag/tests/test_outside_token_tasks.py`

**Interfaces:**
- Consumes: Task 2 models and `tokens`, Task 3 runtime.
- Produces:
  - `intake.start(app, employee: Employee | None, caller: EmployeeKey | PersonalToken, body, idempotency_key)`
    — `employee=None` with a token means Delegate. Hourly limit counts the caller's tasks (key or
    token). The REST and A2A paths pass keys exactly as now.
  - `intake.own_task(app, caller, task_id)` — a task is the caller's when its `key_id` or `token_id`
    matches.
  - `tasks.try_start` for a Delegate task: kind `assistant`, outside thread with null `agent_id`,
    title "From outside: <first 6 words>", label key name = token name.
  - `tasks.reply(app, token, task_id, answer: str) -> EmployeeTask` — only for a `succeeded` task
    of that token whose `question_json` is set; a new task on the same thread (input = the
    answer), queued and started like any; raises `OutsideRefused(409, "That task isn't waiting for a reply.")`.
  - On end, when the job's last message is a `question`, the task stores it in `question_json`;
    `view` adds `"question": str | None`.
  - Labels (approval `_sources`, Work runs, `recent_tasks`) use the token name for token tasks.

- [ ] **Step 1: Write the failing tests**

```python
async def test_a_token_task_on_an_employee_runs_like_a_key_task(running): ...
async def test_a_delegate_task_runs_on_an_outside_thread_as_the_assistant(running): ...
async def test_a_delegate_question_ends_the_task_with_question_set(running): ...
async def test_reply_continues_the_same_thread_as_a_new_task(running): ...
async def test_reply_is_refused_without_a_question_or_for_another_token(running): ...  # Review Focus 4
async def test_token_tasks_count_their_own_hourly_limit(running, settings_low_limits): ...
async def test_approval_cards_name_the_token(running): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** this file and every `test_outside_*.py` → PASS.
- [ ] **Step 5: Commit** `feat(outside): tasks for personal tokens, Delegate questions and replies`

---

### Task 5: `/mcp` for personal tokens

**Files:**
- Create: `services/zerolag/zerolag/outside/account_mcp.py`
- Modify: `services/zerolag/zerolag/outside/guard.py` (a token mode beside the key mode, sharing the body, header and minute-limit code), `services/zerolag/zerolag/app.py` (route + lifespan, like plan 2's MCP)
- Test: `services/zerolag/tests/test_account_mcp.py`

**Interfaces:**
- Produces:
  - `TokenGuard(inner)` (or `KeyGuard(inner, mode="token")`): bearer → `tokens.authenticate`,
    minute limit per token id, 1 MB body, headers; `caller()` returns a `TokenCaller(token, owner_id)`.
  - One `MCPServer(name="Zerolag", instructions="Hand your AI employees tasks and follow them. Actions that change things wait for your approval.")` at `/mcp`, tools:
    - `list_employees() -> [{name, slug, role, status}]` (the token's scope only; `role` = first goal).
    - `ask_employee(employee: str, input: str, data: dict | None = None) -> {task_id, status}` — `employee` is a slug or an exact name (case-insensitive); not in scope or not found → "That AI employee wasn't found."
    - `get_task(task_id)`, `cancel_task(task_id)` — the token's own tasks (REST's view, with `question`).
    - `ask_delegate(input: str) -> {task_id, status}` and `reply(task_id: str, answer: str) -> {task_id, status}` —
      only listed when the token has the Delegate switch; otherwise refused with "This token can't ask Delegate.".
  - Errors as plan 2's MCP: `OutsideRefused` → `ToolError(sentence)`, other → "Something went wrong. Try again.".

- [ ] **Step 1: Write the failing tests** (the `mcp` client over ASGI, as `test_outside_mcp.py`)

```python
async def test_list_employees_shows_only_the_tokens_scope(running): ...
async def test_ask_employee_by_slug_or_name_then_get_task(running): ...
async def test_an_employee_outside_the_scope_is_not_found(running): ...  # Review Focus 1
async def test_delegate_tools_only_with_the_switch(running): ...  # Review Focus 2
async def test_ask_delegate_then_reply_to_its_question(running): ...
async def test_an_expired_token_is_401_and_its_task_carries_on(running): ...  # Review Focus 3
async def test_keys_and_tokens_dont_open_each_others_surfaces(client): ...  # Review Focus 5
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** this file, `test_outside_mcp.py`, `test_outside_guard.py` → PASS.
- [ ] **Step 5: Commit** `feat(outside): Zerolag's own MCP server for personal tokens`

---

### Task 6: Studio and docs

**Files:**
- Create: `apps/studio/app/(studio)/settings/personal-access/page.tsx`, `apps/studio/components/studio/settings/personal-access.tsx`, `apps/studio/lib/personal-tokens.ts`
- Modify: the Settings page (a link to Personal access), Delegate history (token threads listed read-only with "From outside · <token name>"), `README.md`, `docs/agent-builder-capability-levels.md`, `services/zerolag/zerolag/builder/capabilities.py` (`USE`: "…and your own AI tools reach them, and Delegate, through Zerolag's MCP server with a personal token."), `CLAUDE.md` (Level 5 line)
- Test: `apps/studio/tests/personal-access.test.tsx`, plus the route sweep and commit-before-response for the new routes
- The page: list (name, reaches "All AI employees" or their names, Delegate on/off, expires, last used, **Revoke**), **Create token** (name; All / choose employees; Delegate switch with the exact warning; expiry 30 days / 90 days (default) / a date), the token shown once ("Copy it now: it won't be shown again."), and the Claude Code config:
  `{"mcpServers": {"zerolag": {"type": "http", "url": "<public_base_url>/mcp", "headers": {"Authorization": "Bearer <your token>"}}}}` — never a real token.
- [ ] **Step 1: Write the failing tests.** **Step 2: Run** → FAIL. **Step 3: Implement.**
- [ ] **Step 4: Run** `NODE_OPTIONS=--experimental-require-module scripts/check` → fully green. The controller runs the builder evals (about $1.5, needs the repo-root `.env`) and compares with `evals/BASELINE.md`.
- [ ] **Step 5: Commit** `feat(studio): personal tokens for your AI tools`
