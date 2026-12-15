# Outside access, plan 2: AI employees over MCP and A2A — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Each AI employee with outside access also answers as an MCP server
(`start_task`, `get_task`, `cancel_task`) and as an A2A agent (a public card, JSON-RPC
`message/send`, `tasks/get`, `tasks/cancel`, `tasks/list`), with the same keys, limits, queue and
trust rules as its REST tasks API.

**Architecture:** One shared MCP server and one shared A2A handler serve every employee. An ASGI
guard in front of `/employees/<slug>/mcp` and `/employees/<slug>/a2a` does what REST's `_caller`
does (slug, key, rate limit, body size) and puts the caller in a context variable; the tools and
the handler read it. Task creation for all three surfaces goes through one shared intake, so the
input, data, limits, webhook, hourly and cap checks are written once.

**Tech Stack:** FastAPI/Starlette, `mcp` (`MCPServer`, streamable HTTP, stateless, JSON responses),
`a2a-sdk` (`create_jsonrpc_routes`, `RequestHandler`, protobuf types), SQLAlchemy async, pytest;
Studio: Next.js, vitest. No new dependency (both libraries are already in `services/zerolag/pyproject.toml`).

**Spec:** `docs/superpowers/specs/2026-12-15-zerolag-outside-access-design.md` (Part A, "MCP" and
"A2A" paragraphs). Plan 1 (merged, `6a1950f`) built keys, tasks, the REST routes and webhooks:
`docs/superpowers/plans/2026-12-15-outside-access-plan1-employee-rest.md`.

## Global Constraints

- Addresses on the API host: `/employees/<slug>/mcp`, `/employees/<slug>/a2a`,
  `/employees/<slug>/.well-known/agent-card.json`. Registered before REST's catch-all
  `/employees/{slug}/{path:path}` (`outside/routes.py:495`).
- Auth: `Authorization: Bearer zle_…` on MCP and A2A RPC, checked by `outside.keys.authenticate`
  exactly as REST does; the agent card is public but answers 404 unless the employee exists with
  outside access on.
- Same limits as REST: 60 requests a minute per key (`_rate_ok`), 20 new tasks an hour per key,
  body ≤ 1 MB, `input` ≤ 8,000 characters, `data` ≤ 256 KB, the queue cap, the daily cap.
- A transport-level refusal (bad key, paused, rate, body) is an HTTP response with REST's status and
  `{"detail": sentence}` body, never a JSON-RPC result; a refusal inside a call (bad input, unknown
  task) is the protocol's own error (`ToolError` for MCP, `InvalidParamsError`/`TaskNotFoundError`
  for A2A) with REST's plain sentence.
- A caller only ever sees tasks its own key started (REST's `_own_task` rule).
- Every response carries `runtime.proxy.SECURITY_HEADERS` and `Cache-Control: private, no-store`.
- The card shows the employee's name and role summary and one skill ("Hand it a task"); never its
  tools, apps, connections, routines, knowledge bases or owner.
- A2A status mapping: `queued`→`submitted`, `running`→`working`, `waiting`→`input-required` (text:
  "Waiting for the owner's approval: <approval title>."), `succeeded`→`completed`,
  `failed`/`stopped`/`expired`→`failed` (the error sentence as the status message),
  `cancelled`→`canceled`. A completed task carries its result text as one text artifact.
- Errors are plain sentences; user-facing copy says "AI employee".
- Writes are committed before the response (`test_commit_before_response.py`).

## Review Focus

1. **An MCP client without a key, or with another employee's key.** Expect HTTP 401 with `{"detail"}`
   before the MCP layer runs, never a tool list. Test in Task 2.
2. **A retried A2A `message/send` (same `messageId`).** Expect one task, returned again. Test in Task 4.
3. **`tasks/get` or `tasks/cancel` for another key's task id.** Expect `TaskNotFoundError` with
   "There's no task with that id.", the same as an unknown id. Test in Task 4.
4. **A 2 MB body to `/mcp` or `/a2a`.** Expect 413 from the guard, before any JSON is parsed. Test in Task 2.
5. **A2A `message/send` with a `taskId` of an existing task (more input).** Expect
   `InvalidParamsError` "A task from outside can't take more input. Start a new task." and no change
   to that task. Test in Task 4.

---

### Task 1: One intake for every surface

**Files:**
- Create: `services/zerolag/zerolag/outside/intake.py`
- Modify: `services/zerolag/zerolag/outside/routes.py` (`create` calls the intake; `_input`, `_data`, `_limits`, `_webhook`, `_check_can_start`, `_existing` move to the intake)
- Test: `services/zerolag/tests/test_outside_intake.py`; `tests/test_outside_routes.py` must pass unchanged

**Interfaces:**
- Produces (`outside/intake.py`):
  - `async def start(app, employee: Employee, key: EmployeeKey, body: dict, idempotency_key: str | None) -> EmployeeTask`
    — validates `body` (fields `input`, `data`, `limits`, `webhook_url`, unknown fields refused),
    returns the existing task for a repeated idempotency key before any other check, then the
    hourly and cap checks, then `tasks.create_task`. Raises `OutsideRefused` with REST's exact
    statuses and sentences (moved from `routes.py`, names unchanged).
  - `async def own_task(app, key: EmployeeKey, task_id: str) -> EmployeeTask` — moved from
    `routes._own_task`; raises `OutsideRefused(404, TASK_NOT_FOUND)`.
  - The sentence constants used by both now live in `intake.py`; `routes.py` imports them.

- [ ] **Step 1: Write the failing tests**

```python
async def test_start_refuses_bad_input_with_rests_sentence(app, outside_employee_key): ...
async def test_start_returns_the_same_task_for_a_repeated_idempotency_key(app, outside_employee_key): ...
async def test_start_refuses_past_the_hourly_limit(app, settings_low_limits, outside_employee_key): ...
async def test_own_task_hides_another_keys_task(app, outside_employee_key): ...
```

- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_outside_intake.py -v` → FAIL (no module).
- [ ] **Step 3: Move the code; `routes.create` keeps parsing the body and the `Idempotency-Key` header, then calls `intake.start`.**
- [ ] **Step 4: Run** `tests/test_outside_intake.py tests/test_outside_routes.py tests/test_route_sweep.py` → PASS.
- [ ] **Step 5: Commit** `refactor(outside): one intake for tasks from every surface`

---

### Task 2: The guard in front of MCP and A2A

**Files:**
- Create: `services/zerolag/zerolag/outside/guard.py`
- Test: `services/zerolag/tests/test_outside_guard.py`

**Interfaces:**
- Consumes: `routes._authenticate`, `routes._rate_ok`, `runtime.proxy._read_body` (limit 1 MB, the
  same slow-body timeout REST uses), `SECURITY_HEADERS`.
- Produces:
  - `@dataclass(frozen=True) class Caller: employee: Employee; key: EmployeeKey; slug: str`
  - `CALLER: ContextVar[Caller]` and `def caller() -> Caller` (raises `LookupError` when unset).
  - `class KeyGuard` — an ASGI app wrapping an inner ASGI app: `KeyGuard(inner, *, require_key: bool = True)`.
    For a request at `/employees/<slug>/…` it validates the slug, authenticates the bearer,
    applies the per-minute limit, reads the body (≤ 1 MB) and replays it to `inner` with `CALLER`
    set; refusals answer `{"detail": sentence}` with REST's status (`401` adds
    `WWW-Authenticate: Bearer`, `429` adds `Retry-After: 60`). Every response gets the security
    and no-store headers. With `require_key=False` (the card) it only checks the employee exists
    with outside access on (404 otherwise), sets no caller and reads no body.
  - The slug comes from the path (`scope["path_params"]["slug"]` when mounted under a route with
    `{slug}`; parse it from `scope["path"]` otherwise).

- [ ] **Step 1: Write the failing tests** (wrap a tiny echo ASGI app that returns `caller().key.id`)

```python
async def test_no_key_is_401_with_detail_and_challenge(client, outside_employee): ...
async def test_another_employees_key_is_401(client, two_outside_employees): ...
async def test_a_paused_employee_is_409(client, outside_employee_key): ...
async def test_a_body_over_1mb_is_413_before_the_inner_app_runs(client, outside_employee_key): ...  # Review Focus 4
async def test_the_minute_limit_is_shared_with_rest(client, settings_low_limits, outside_employee_key): ...
async def test_the_inner_app_sees_the_caller_and_the_whole_body(client, outside_employee_key): ...
async def test_card_mode_needs_no_key_but_outside_access_on(client, outside_employee): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(outside): a key guard for the MCP and A2A surfaces`

---

### Task 3: MCP at `/employees/<slug>/mcp`

**Files:**
- Create: `services/zerolag/zerolag/outside/mcp.py`
- Modify: `services/zerolag/zerolag/app.py` (mount before the outside REST router's catch-all; run the MCP session manager in `_lifespan`)
- Test: `services/zerolag/tests/test_outside_mcp.py`

**Interfaces:**
- Consumes: Task 1 `intake.start`, `intake.own_task`; Task 2 `KeyGuard`, `caller()`;
  `tasks.view`, `tasks.cancel`.
- Produces:
  - `def build(app) -> tuple[MCPServer, Starlette app]` — one `MCPServer(name="Zerolag AI employee",
    instructions="Hand this AI employee a task. Actions that change things wait for its owner's approval.")`,
    streamable HTTP, `stateless_http=True`, `json_response=True`, DNS-rebinding protection off (every
    request carries the bearer key), served behind `KeyGuard` at `/employees/{slug}/mcp`.
  - Tools (names and parameters fixed; descriptions in plain words):
    - `start_task(input: str, data: dict | None = None) -> {"task_id": str, "status": str}` —
      `intake.start(app, caller().employee, caller().key, {"input": …, "data": …}, None)`.
    - `get_task(task_id: str) -> dict` — the REST task view of the caller's own task.
    - `cancel_task(task_id: str) -> dict` — cancels the caller's own task, returns its view.
  - `OutsideRefused` inside a tool → `ToolError(sentence)`; anything unexpected → logged with its
    type only, `ToolError("Something went wrong. Try again.")`.

- [ ] **Step 1: Write the failing tests** (use the `mcp` client over an httpx ASGI transport, as
  `templates/task/tests/test_mcp_a2a.py::mcp_session` does)

```python
async def test_list_tools_shows_the_three_tools(running, outside_employee_key): ...
async def test_start_then_get_a_task_over_mcp(running, outside_employee_key): ...
    # result text equals REST GET /v1/tasks/{id} for the same task
async def test_another_keys_task_is_a_tool_error_not_found(running, two_keys_one_employee): ...
async def test_bad_input_is_a_tool_error_with_rests_sentence(running, outside_employee_key): ...
async def test_mcp_tasks_obey_the_hourly_limit_with_rest(running, settings_low_limits, outside_employee_key): ...
async def test_no_key_never_reaches_the_tool_list(client, outside_employee): ...  # Review Focus 1
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** this file and `tests/test_outside_routes.py` → PASS.
- [ ] **Step 5: Commit** `feat(outside): AI employees answer over MCP`

---

### Task 4: A2A at `/employees/<slug>/a2a` and its card

**Files:**
- Create: `services/zerolag/zerolag/outside/a2a.py`
- Modify: `services/zerolag/zerolag/app.py` (mount before the catch-all)
- Test: `services/zerolag/tests/test_outside_a2a.py`

**Interfaces:**
- Consumes: Task 1, Task 2, `tasks.view`, `tasks.cancel`, `employees.identity.load_plan` (for the card).
- Produces:
  - `GET /employees/{slug}/.well-known/agent-card.json` behind `KeyGuard(require_key=False)`: name =
    plan `role.name`, description = the first goal line of the role (≤ 200 chars), version = the
    plan version, interfaces JSON-RPC 1.0 and 0.3 at `<public_base_url>/employees/<slug>/a2a`,
    `capabilities: streaming=false, push_notifications=true`, one skill `{id: "task", name: "Hand it a task"}`,
    bearer security scheme. Nothing else from the plan.
  - `class EmployeeTaskHandler(RequestHandler)` registered with `create_jsonrpc_routes(handler,
    "/employees/{slug}/a2a", enable_v0_3_compat=True)` behind `KeyGuard`:
    - `on_message_send`: text parts → `input`; the first data part → `data`;
      `configuration.task_push_notification_config.url` → `webhook_url`; `message.message_id` →
      idempotency key (≤ 200 chars, else `InvalidParamsError(BAD_IDEMPOTENCY_KEY)`); a message with
      `task_id` set → `InvalidParamsError("A task from outside can't take more input. Start a new task.")`.
      Returns the A2A task at once.
    - `on_get_task`, `on_cancel_task` (idempotent on ended tasks), `on_list_tasks` (this key's tasks,
      newest first, page size 1–100 default 20, `page_token` = REST's cursor).
    - `on_message_send_stream`, `on_subscribe_to_task` and every push-config method except reading
      the one set at send: `UnsupportedOperationError` with a plain sentence.
  - `def a2a_task(view: dict) -> A2ATask` — the mapping in Global Constraints; the waiting text uses
    the first pending approval's title; `context_id` = task id.

- [ ] **Step 1: Write the failing tests** (JSON-RPC posts as `templates/task/tests/test_mcp_a2a.py` sends them)

```python
async def test_the_card_is_public_and_shows_only_name_role_and_one_skill(client, outside_employee): ...
    # no tool, app, routine, knowledge base or owner email in the JSON
async def test_the_card_is_404_when_outside_access_is_off(client, outside_employee): ...
async def test_message_send_starts_a_task_and_returns_it(running, outside_employee_key): ...
async def test_a_retried_message_id_returns_the_same_task(running, outside_employee_key): ...  # Review Focus 2
async def test_waiting_for_approval_is_input_required_with_the_title(running, outside_employee_key): ...
async def test_a_completed_task_carries_its_result_as_an_artifact(running, outside_employee_key): ...
async def test_another_keys_task_is_task_not_found(running, two_keys_one_employee): ...  # Review Focus 3
async def test_more_input_to_a_task_is_refused(running, outside_employee_key): ...  # Review Focus 5
async def test_streaming_is_unsupported_with_a_sentence(running, outside_employee_key): ...
async def test_v03_clients_get_the_same_answers(running, outside_employee_key): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(outside): AI employees answer as A2A agents`

---

### Task 5: Route sweep, commit-before-response, Studio and docs

**Files:**
- Modify: `services/zerolag/tests/test_route_sweep.py` (`test_route_sweep_employee_routes_take_an_employee_key`: the new routes; the card is public like `/health`), `services/zerolag/tests/test_commit_before_response.py` (an MCP `start_task` and an A2A `message/send` are visible to a second session the moment the response arrives)
- Modify: `apps/studio/lib/employees.ts` (`mcpSnippet(baseUrl)`, `a2aCardUrl(baseUrl)`), `apps/studio/components/studio/employee/outside-access.tsx` (two more copy boxes under the curl snippet: the MCP client config JSON with `"headers": {"Authorization": "Bearer <your key>"}` and the A2A card address), `apps/studio/tests/outside-access.test.tsx`
- Modify: `README.md` (outside access: MCP config and A2A curl examples, the status mapping, what's unsupported), `docs/agent-builder-capability-levels.md` (Level 5 note: MCP and A2A built), `services/zerolag/zerolag/builder/capabilities.py` (`USE`: "over a REST API, MCP or A2A")
- [ ] **Step 1: Write the failing tests** (sweep, commit-before-response, the two Studio snippets).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.**
- [ ] **Step 4: Run** `NODE_OPTIONS=--experimental-require-module scripts/check` → all green except the known `employee-workspace.test.tsx` date test, which fails on `main` too. Run the builder evals (`cd services/zerolag && uv run python -m zerolag.evals.run`, about $1.5, needs the repo-root `.env`) and compare with `evals/BASELINE.md`.
- [ ] **Step 5: Commit** `feat(outside): MCP and A2A in the Studio and the docs`
