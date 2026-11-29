# Zerolag Level 3, plan 1 — the `task@1` template — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A third agent template, `task@1.0`, whose agents run long research and batch tasks that survive `kill -9`, restarts and redeploys. It has an async REST/MCP/A2A API, limits, retries and signed webhooks, and it runs standalone with `docker compose up`.

**Architecture:** `templates/task/skeleton/` is a self-contained FastAPI package like `chat` and `io`.
- **Durable execution.** DBOS Transact (MIT, pinned `3.7.0`) runs inside the package, behind one facade module (`app/durable.py`). It is the only module that imports `dbos`.
- **Where steps are saved.** DBOS checkpoints each step to the agent's own SQLite (`data/dbos.sqlite`) or Postgres (`DATABASE_URL`).
- **Large data stays out of DBOS.** Transcripts, tool results, notes, items and progress events live in our own tables (`app/taskstore.py`). Step outputs carry only small values and IDs.
- **Restarts and redeploys.** At startup, `recover()` forks tasks pending on older versions onto the current one.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async, DBOS Transact 3.7.0, anthropic SDK, httpx2, mcp, a2a-sdk, pytest, pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-11-29-zerolag-level3-design.md`. Read §5 (spike results), §6.1–6.9 and §6.13. Plan 2 does the Zerolag side (§6.10–6.11), and plan 3 does Studio (§6.12). Neither is part of this plan.

## Global Constraints

- **Dependencies.**
  - The only new dependency is `dbos==3.7.0`, exact pin. Add it to the task skeleton's `pyproject.toml` and the root `[dependency-groups] dev`.
  - Never install `dbos-enterprise` and never use the DBOS Conductor or console.
  - Every other dependency already exists.
- **DBOS stays inside `app/durable.py` and `app/workflows.py`.** Only these may `import dbos`. A test greps the package for it.
- **Workflow bodies are deterministic.** They only call steps and facade functions. Clocks, random IDs, model calls, tool calls and database writes happen inside steps.
- **Step outputs are small.** Each is at most 2 KB of JSON (IDs, counts, short status). Large data goes in `taskstore` tables.
- **Template version.** `templates/task/template.yaml` uses `name: task`, `version: "1.0"`. The `chat` and `io` versions are untouched in this plan (plan 2 moves them to `"1.0"`).
- **`application_version`** is `task@1.0+<build>`. `<build>` is `agent.yaml`'s `build` key, default `local`.
- **Limits.** All defaults and maximums are exact.

  | Limit | Default | Maximum |
  |---|---|---|
  | Running time | 30 min | 240 min |
  | Tool calls | 150 | 1,000 |
  | Cost | $2.00 | $20.00 |
  | Item time | 5 min | — |
  | Batch items per task | — | 1,000 |
  | Items running at once (`item_concurrency`) | 4 | 8 |
  | Running tasks per agent (`concurrency`) | 3 | 10 |
  | Queued tasks | — | 100 |
  | Task expiry | 24 h after creation | — |
  | Notes | 2,000 chars each | 200 per task |

- **Task statuses:** `queued`, `running`, `succeeded`, `failed`, `cancelled`, `stopped`, `interrupted`.
- **Item statuses:** `queued`, `running`, `succeeded`, `failed`, `skipped`.
- **Event types:** `status`, `plan`, `note`, `tool_call`, `item_done`, `limit`, `cost`.
- **Exact user-facing sentences.** Every one lives in `app/messages.py`, and tests import from there:
  - `STOPPED_TIME` = `"Stopped after {minutes} minutes. Here is what it found so far."`
  - `STOPPED_CALLS` = `"Stopped after {n} searches and page reads. Here is what it found so far."`
  - `STOPPED_COST` = `"Stopped after spending ${usd:.2f}. Here is what it found so far."`
  - `EXPIRED` = `"This task couldn't finish within a day. Start it again."`
  - `INTERRUPTED_UPDATE` = `"This task was stopped by an update to the agent. Start it again."`
  - `TOO_MANY_QUEUED` = `"This agent has too many tasks waiting. Try again later."`
  - `DRAINING` = `"This agent is restarting. Try again in a minute."`
  - `USE_TASKS` = `"This agent works on long tasks. Start one with POST /v1/tasks."`
  - `UNKNOWN_OUTCOME` = `"This action may or may not have happened. Check before trying again."`
  - `LIMIT_TOO_HIGH` = `"A task can't raise the agent's {name} limit (at most {max})."`
  - `IDEMPOTENCY_CONFLICT` = `"That Idempotency-Key was already used for a different task."`
  - `BAD_WEBHOOK_URL` = `"The webhook URL must be a public https address."`
  - `CANCELLED` = `"The task was cancelled."`
  - `ALL_ITEMS_FAILED` = `"Every item failed."`
- **Retries.**
  - Model calls are retried with `MODEL_ATTEMPTS = 5`, backoff `min(60, 2 * 2**(attempt-1))` seconds with ±20% jitter, on 429, 5xx, timeouts and connection errors.
  - Never on other 4xx.
  - Tool calls are not retried by the engine.
- **Webhooks.**
  - Standard Webhooks: headers `webhook-id`, `webhook-timestamp`, `webhook-signature`.
  - The signature is `v1,` plus the base64 of HMAC-SHA256 over `f"{id}.{timestamp}.{body}"`, keyed with the base64-decoded part of `whsec_…`.
  - Backoff after attempts: `(30, 120, 600, 3600, 21600, 86400)` seconds, which makes 7 attempts in total.
  - Timeout 10 s, no redirects, response body ignored.
  - Only public `https` destinations.
- **Tool results are untrusted data.** They are wrapped as today (`tools.UNTRUSTED`), and so are notes when shown back to the model.
- **Plain-sentence errors** that never leak keys, URLs or headers.
- **Copied files.** `app/model.py`, `app/tools.py`, `app/auth.py`, `Dockerfile` and `.dockerignore` stay byte-identical across `chat`, `io` and `task`. `templates/test_shared_files.py` is extended to all three. Any change to them is made in all three.
- **Tool registry drift.** `templates/_shared/tools/registry.py` stays identical to `services/zerolag/zerolag/tools/registry.py`. That is the existing drift test.
- **Commits** are Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Work happens on branch `feat/l3-task-template` in a worktree under `.worktrees/`.

## Review Focus

1. **A task cancelled while it is still `queued`,** before DBOS ever started it. It must end `cancelled` and never start later. Pinned in Task 8.
2. **A restart while an SSE client is connected.** The client reconnects with `Last-Event-ID` and gets only newer events, with no duplicates or gaps. Pinned in Task 8.
3. **A batch item whose input is a huge string,** or deeply nested JSON. It is refused at task creation with a sentence, not mid-run. Per-item cap 16 KB, whole input cap 2 MB. Pinned in Task 7.
4. **A model reply with no text and no tool call,** for example an empty `max_tokens` cut, in the middle of a long research task. That turn is retried once as a new step; then the task ends `failed` with the model's sentence, keeping its notes. Pinned in Task 6.
5. **A webhook URL that resolves to a private address later,** through DNS change or rebinding. It is checked at every delivery attempt, not only at task creation. Pinned in Task 9.

---

### Task 1: The `task` template scaffold

**Files:**
- Create:
  - `templates/task/template.yaml`
  - `templates/task/skeleton/` with:
    - copies of `chat`'s `app/__init__.py`, `app/model.py`, `app/tools.py`, `app/auth.py`, `Dockerfile`, `.dockerignore`;
    - new `app/settings.py`, `app/messages.py`, `app/main.py` (skeleton only: `/health`);
    - `agent.yaml.j2`, `pyproject.toml`, `.env.example.j2`.
- Modify:
  - `templates/test_shared_files.py` (three templates);
  - `templates/conftest.py` (a `TASK_PRD` fixture and `render("task", …)` support);
  - root `pyproject.toml` (dev group gets `dbos==3.7.0`).
- Test: `templates/task/tests/test_scaffold.py`

**Interfaces:**
- Produces:
  - `Settings` (frozen dataclass), with the fields of `chat`'s `Settings` plus:
    - `webhook_secret: str` (env `WEBHOOK_SECRET`, may be empty: then no webhooks);
    - `data_dir: Path` (= `root / "data"`);
    - `dbos_url: str`, which is `sqlite:///{data_dir}/dbos.sqlite` when `database_url` is SQLite, or else the Postgres URL in plain `postgresql://` form for DBOS;
    - `build: str` (from `agent.yaml` `build`, default `"local"`);
    - `grace_s: int = 20`.
  - `Settings.task -> TaskSpec`, a frozen dataclass:
    - `shape: Literal["research","batch"]`, `output: Literal["text","json"]`, `output_schema: dict | None`;
    - `limits: Limits` (Task 4), `concurrency: int`, `item_concurrency: int`;
    - `summary: bool` (batch: write a final summary).
  - `Settings.app_version -> str` = `f"task@{template_version}+{build}"`.
  - `app.messages` holds every sentence from Global Constraints.
- `agent.yaml.j2` renders:
  - the `chat` keys, plus `template: task@1.0`;
  - `task: {shape, output, limits: {time_minutes, tool_calls, cost_usd}, concurrency, item_concurrency, summary}` from `prd.task`;
  - `build: {{ build | default("local") }}`;
  - `prices: {{ model_prices | default(none) | tojson }}`, where `model_prices` is `{input_per_mtok, output_per_mtok}` (Zerolag supplies it in plan 2).

- [ ] **Step 1: Write the failing tests** in `test_scaffold.py`:
  - `test_renders_and_serves_health`: render `TASK_PRD`, import it, and `GET /health` returns `{"status": "ok"}`.
  - `test_agent_yaml_has_task_section`:
    - the rendered `agent.yaml` has `template == "task@1.0"`;
    - `task.shape == "research"`;
    - `task.limits == {"time_minutes": 30, "tool_calls": 150, "cost_usd": 2.0}`;
    - `build == "local"`.
  - `test_app_version`: `Settings(...).app_version == "task@1.0+local"`. With `agent.yaml` `build: bld_x` it is `"task@1.0+bld_x"`.
  - `test_dbos_url_follows_database_url`:
    - SQLite gives a URL ending `/data/dbos.sqlite`;
    - `DATABASE_URL=postgres://u:p@h/db` gives `dbos_url == "postgresql://u:p@h/db"`;
    - `database_url` uses `postgresql+asyncpg://`.
  - `test_only_durable_modules_import_dbos`: grep the rendered `app/` and assert that only `durable.py` and `workflows.py` contain `import dbos` or `from dbos`. It passes trivially now and guards later tasks.
  - In `test_shared_files.py`, parametrise over `("chat","io","task")` pairs for the copied files listed in Global Constraints. The `SHARED` list keeps `chat`/`io`-only files (`a2a.py`, `main.py`, `store.py`, `settings.py`, `.env.example.j2`, `docker-compose.yml.j2`) comparing just `chat` against `io`.
- [ ] **Step 2: Run them** and check they fail: `uv run pytest templates/task templates/test_shared_files.py -q`. They fail because the template is missing.
- [ ] **Step 3: Implement the scaffold.**
  - `TASK_PRD` in conftest is `PRD` with `template: "task"` and `task: {shape: "research", output: "text", limits: {timeMinutes: 30, toolCalls: 150, costUsd: 2.0}, concurrency: 3, itemConcurrency: 4, summary: false}`. The PRD uses camelCase keys, as Zerolag's `by_alias` dump does.
  - `Settings.task` validates against the maximums (Task 4's `Limits.check_ceiling`) and raises `ValueError` with a sentence.
- [ ] **Step 4: Run** `uv run pytest templates -q`. Expected: all pass, including the existing `chat`/`io` suites.
- [ ] **Step 5: Commit** with `feat(task): task@1.0 template scaffold`.

### Task 2: Model retries and per-call cost

**Files:**
- Modify: `templates/{chat,io,task}/skeleton/app/model.py`, identically.
- Create: `templates/task/skeleton/app/retry.py`.
- Test: `templates/task/tests/test_model_retry.py`

**Interfaces:**
- Produces:
  - **`ModelError`** gains `status_code: int | None` and `retryable: bool`.
    - `retryable` is true for 429, ≥ 500, timeouts and connection errors, **except** when the response carries `x-should-retry: false`. Zerolag's gateway sends that header with its daily-cap and agents'-share refusals, which must never be retried.
    - The message text is unchanged, so `chat`/`io` behaviour and tests don't change.
  - **`Usage`** gains `cost_usd: float | None = None`.
    - `Model.complete` reads the response header `x-zerolag-cost-usd` when present, via the SDK's raw response.
    - `Usage.__add__` adds costs, treating `None` as unknown: an unknown plus anything is the known part. It keeps a separate `cost_known: bool` that is false once any part was unknown.
  - **`retry.with_model_retries(fn: Callable[[], Awaitable[T]], *, sleep=asyncio.sleep) -> T`**: up to `MODEL_ATTEMPTS = 5` attempts, using the backoff in Global Constraints. It re-raises the last `ModelError`.
  - **`retry.cost_of(usage: Usage, prices: dict | None) -> float`**: `usage.cost_usd` when known, else `input_tokens*in/1e6 + output_tokens*out/1e6` from the prices, else `0.0`.

- [ ] **Step 1: Write the failing tests.**
  - `test_retryable_statuses`: 429/500/503 give `retryable` true; 400/401/403 false. Use the conftest fake model's error responses.
  - `test_retries_then_succeeds`: two 529s then 200 means 3 attempts, the result is returned, and the injected `sleep` was called with values in `[1.6, 2.4]` and `[3.2, 4.8]`.
  - `test_never_retries_400`: one attempt, then it raises.
  - `test_never_retries_cap_refusal`: a 429 with `x-should-retry: false` is tried once and is `retryable == False`, and the message is the gateway's sentence.
  - `test_cost_from_header`: the fake model sets `x-zerolag-cost-usd: 0.0123`, and `usage.cost_usd == 0.0123`.
  - `test_cost_from_prices`: no header, and prices `{input_per_mtok: 3, output_per_mtok: 15}` with 1,000 in and 100 out give `0.0045`.
- [ ] **Step 2: Run** and check they fail: `uv run pytest templates/task/tests/test_model_retry.py -q`.
- [ ] **Step 3: Implement** the changes in all three `model.py` files and add `retry.py`.
- [ ] **Step 4: Run** `uv run pytest templates -q`. Expected: all pass, and the shared-file test stays green.
- [ ] **Step 5: Commit** with `feat(templates): model errors say if they're retryable; per-call cost`.

### Task 3: The task store

**Files:**
- Create: `templates/task/skeleton/app/taskstore.py`
- Test: `templates/task/tests/test_taskstore.py`

**Interfaces:**
- Produces:
  - **SQLAlchemy models** on the package's own `Base`: `Task`, `TaskEvent`, `TaskItem`, `TaskTurn`, `TaskNote`, `WebhookDelivery`.
    - Columns per spec §6.4, plus these on `Task`: `plan_snapshot: JSON` (prompt text, shape, tool names, limits, output schema, taken at creation) and `running_s: float` (accumulated running time).
    - `Task.id` = `"task_" + uuid4().hex`.
  - **`TaskStore(database_url)`** with `start()` and `stop()`, which create tables as `store.Store` does, then:
    - `create(input, items, instruction, limits, webhook_url, idempotency_key, plan_snapshot) -> tuple[Task, bool]`. The bool is `True` when created, `False` when an existing task with the same `idempotency_key` and equal body was returned. A different body raises `IdempotencyConflict`.
    - `get(task_id) -> Task | None`
    - `page(status: str | None, limit: int, cursor: int | None) -> tuple[list[Task], int | None]`
    - `set_status(task_id, status, *, error=None, result=None) -> None`. It stamps `started_at`/`finished_at`, and terminal statuses are final: setting any status on a terminal task is a no-op.
    - `add_usage(task_id, *, tokens_in, tokens_out, cost_usd, tool_calls, running_s) -> TaskUsage`
    - `append_event(task_id, type, data) -> int` returns the new per-task `seq`, starting at 1 and gapless.
    - `events_after(task_id, seq, limit=500) -> list[TaskEvent]`
    - `put_items(task_id, items: list[Any])`, `item(task_id, index)`, `set_item(...)`, `items_page(task_id, cursor, limit)`
    - `save_turn(task_id, step_key, messages) -> int` (the turn ID), `turns(task_id, last_n)`
    - `set_plan(task_id, items)`, `add_note(task_id, text, sources) -> int`, `notes(task_id)`
    - `count(status) -> int`
  - **`TaskUsage`** is a frozen dataclass: `tokens_in`, `tokens_out`, `cost_usd`, `tool_calls`, `running_s`.

- [ ] **Step 1: Write the failing tests**, run on both SQLite and Postgres (Postgres when `ZEROLAG_TEST_POSTGRES_URL` is set, else skipped).
  - `test_create_and_get`
  - `test_idempotent_create_returns_existing`
  - `test_idempotency_conflict_raises`
  - `test_event_seq_is_gapless_under_concurrency`: 50 concurrent `append_event` calls give `seq` values exactly 1..50.
  - `test_terminal_status_is_final`
  - `test_events_after`
  - `test_items_page`
  - `test_notes_capped`: the 201st note raises `NoteLimit`, and a note over 2,000 characters is cut to 2,000.
- [ ] **Step 2: Run** and check they fail: `uv run pytest templates/task/tests/test_taskstore.py -q`.
- [ ] **Step 3: Implement.** The gapless `seq` is assigned inside the insert's transaction as `max(seq)+1` for the task, with a unique `(task_id, seq)` constraint and one retry on conflict.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(task): task store`.

### Task 4: Limits

**Files:**
- Create: `templates/task/skeleton/app/limits.py`
- Test: `templates/task/tests/test_limits.py`

**Interfaces:**
- Produces:
  - **`Limits`**, a frozen dataclass: `time_s: int = 1800`, `tool_calls: int = 150`, `cost_usd: float = 2.0`, `item_time_s: int = 300`.
    - `Limits.from_spec(d)` reads `agent.yaml` minutes.
    - `Limits.check_ceiling()` raises `ValueError` above the maximums.
    - `Limits.lowered(request: dict | None) -> Limits`. The request keys are `time_minutes`, `tool_calls`, `cost_usd`. A value above the agent's raises `LimitTooHigh(LIMIT_TOO_HIGH…)`; values ≤ 0 raise.
  - **`stop_reason(usage: TaskUsage, limits: Limits) -> str | None`** returns `STOPPED_TIME`, `STOPPED_CALLS` or `STOPPED_COST`, formatted, or `None`. Order: cost, then calls, then time.
  - **`expired(created_at, now) -> bool`** is true at 24 h or more.

- [ ] **Step 1: Write the failing tests.**
  - `test_defaults`
  - `test_lowered_only_lowers`: `{"cost_usd": 5}` on a $2 agent raises, and `{"cost_usd": 1}` gives 1.0.
  - `test_stop_reason_each` covers each sentence, exactly formatted. For example, 1,800 s running gives `"Stopped after 30 minutes. Here is what it found so far."`
  - `test_queued_time_not_counted`: only `running_s` is compared, never wall clock.
  - `test_expired_at_24h`
- [ ] **Step 2: Run** the tests and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests and check they pass.
- [ ] **Step 5: Commit** with `feat(task): task limits`.

### Task 5: The durable facade, recover and graceful stop

**Files:**
- Create:
  - `templates/task/skeleton/app/durable.py`
  - `templates/task/skeleton/app/workflows.py` (in this task only a trivial `noop_task` workflow, for the facade tests)
  - `templates/task/tests/durability/harness.py`: starts a rendered package as a subprocess with `uvicorn` on a free port and its own data dir, waits for `/health`, supports `kill -9` and restart, and accepts a fake-model URL. It reuses the conftest fake model served over a local HTTP server.
- Test: `templates/task/tests/test_durable.py`

**Interfaces:**
- Consumes: `Settings` (Task 1), `TaskStore` (Task 3).
- Produces:
  - **`Durable(settings, store)`**:
    - `launch()` configures DBOS with `{"name": "agent", "system_database_url": settings.dbos_url, "application_version": settings.app_version}` and calls `DBOS.launch()`.
    - `start(task_id, workflow: str) -> str` starts the named workflow with `task_id` as its only argument and returns the DBOS workflow ID, which it also stores on `Task.workflow_id`.
    - `cancel(task_id) -> None` cancels the stored workflow ID and is idempotent.
    - `recover() -> RecoverReport(resumed: int, forked: int, interrupted: int)`
    - `shutdown(grace_s) -> None`
  - **`recover()` rules (spec §6.3):**
    - Workflows from the same `application_version` are left to DBOS.
    - Pending workflows from an older version with the same template major (`task@1.`), whose task's `plan_snapshot.shape` equals the current shape: cancel, then `fork_workflow(id, start_step, application_version=current)`. `start_step` is the first step number in `DBOS.list_workflow_steps` that has no output and no error, or else `len(steps)`. Store the new workflow ID on the task.
    - All other pending ones: the task ends `interrupted` with `INTERRUPTED_UPDATE`.
    - Tasks past 24 h end `interrupted` with `EXPIRED`.
  - **Draining:** `Durable.draining: bool` is set by `shutdown`, and new starts raise `Draining`.
  - **DBOS singleton:** DBOS is one per process. `launch()` refuses a second live instance with `RuntimeError`, and `shutdown()` calls `DBOS.destroy()`. The in-process tests run one task app at a time; an autouse fixture resets DBOS between tests.

- [ ] **Step 1: Write the failing tests.**
  - `test_noop_workflow_runs` (in-process)
  - `test_kill_and_resume_same_version` (subprocess): start `noop_task` (5 steps, each appending an event), `kill -9` after event 3, restart, and assert the task completes. Event steps 1–3 are not appended twice: the events are exactly seq 1..5, or 1..5 plus one repeat of the in-flight step, which is asserted at most once.
  - `test_redeploy_forks_onto_new_version` (subprocess): same, but restart with `agent.yaml` `build: v2`. The task completes and `Task.workflow_id` changes.
  - `test_different_shape_interrupts`: restart with `task.shape` changed. The task is `interrupted` with `INTERRUPTED_UPDATE`.
  - `test_expired_interrupts`: a task created 25 h ago (clock injected) is `interrupted` with `EXPIRED` on `recover()`.
  - `test_draining_refuses_start`
- [ ] **Step 2: Run** and check they fail: `uv run pytest templates/task/tests/test_durable.py -q`.
- [ ] **Step 3: Implement.** Graceful stop is wired in `main.py`'s lifespan: on exit, `shutdown(settings.grace_s)` waits up to `grace_s` for running steps, then destroys DBOS.
- [ ] **Step 4: Run** the tests. Expected: PASS. The subprocess tests take under 60 s in total.
- [ ] **Step 5: Commit** with `feat(task): durable facade with recover, fork and graceful stop`.

### Task 6: The research shape

**Files:**
- Create:
  - `templates/task/skeleton/app/context.py`
  - `templates/task/skeleton/app/internal_tools.py`
- Modify:
  - `templates/task/skeleton/app/workflows.py`: `research_task`
  - `templates/_shared/tools/registry.py` and `services/zerolag/zerolag/tools/registry.py`, identically: the `repeatable` flag
- Test:
  - `templates/task/tests/test_context.py`
  - `templates/task/tests/test_research.py`

**Interfaces:**
- Consumes: `TaskStore`, `Limits`/`stop_reason`, `with_model_retries`/`cost_of`, `ToolAdapter.invoke(name, input, run_id) -> Outcome` (`run_id` = task ID), `Durable`.
- Produces:
  - **The tool registry flag:** `ToolSpec.repeatable: bool = True`. All five built-in tools are repeatable.
  - **`internal_tools.SPECS`**, the three internal tools the model is offered alongside the plan's tools:
    - `update_plan{items:[{text,status: "todo"|"doing"|"done"}]}`
    - `write_note{text, sources:[url]}`
    - `finish{report}` (text output) or `finish{result}` (JSON output, validated against the snapshot's output schema)
  - **`context.CONTEXT_VERSION = 1`.**
  - **`context.build_context(task, plan, notes, turns, *, budget_chars=120_000) -> tuple[str, list[dict]]`** is pure and returns (system addendum, messages). In order:
    1. the task text;
    2. the current plan;
    3. the notes, wrapped as untrusted data. All notes are in full while they fit within 40% of the budget. Past that, the newest notes are in full and older ones become one-line titles (first 80 characters).
    4. the last 6 tool exchanges in full;
    5. one line per older tool call: `- {name}({short input}) → ok|failed`.
  - **`research_task(task_id)` workflow.** Each loop iteration is one model turn: a step that saves the turn, returns `{turn_id, tool_calls:[{id,name}], finished}`, and adds usage and cost. Then one step per tool call, recording a `tool_call` event; internal tools are steps too.
    - Before every model turn and tool call: `stop_reason()` and the cancel flag.
    - On a limit: a `finalise` step asks the model once, with no tools, for the best report from plan and notes. The task ends `stopped` with the sentence and that partial result.
    - On `finish`: `succeeded`.
    - On a `ModelError` after retries: `failed` with its message, keeping the notes.
    - On a non-retryable 429 (the daily cap or the agents' share): the task ends `stopped`, with the gateway's sentence as `error`, and the partial result is built from plan and notes without another model call. The result is the notes formatted as a report.
  - **Tools offered** = the snapshot's tool names that are also still in the current `agent.yaml` `tools` (spec §6.3). Internal tools are always offered.
  - **Unknown-outcome guard:** inside the tool step, when `REGISTRY[name].repeatable` is false and DBOS reports this step's attempt > 1 (from the facade's `step_attempt()`), the step returns `Outcome(ok=False, error=UNKNOWN_OUTCOME)` without calling the tool.

- [ ] **Step 1: Write the failing tests.**
  - `test_context_golden`: three fixture states (fresh; 10 tool calls; 300 notes over budget) match checked-in golden JSON in `tests/golden/context_v1_*.json`. A change to `build_context` must bump `CONTEXT_VERSION` and its goldens.
  - `test_notes_wrapped_untrusted`: notes appear inside the `UNTRUSTED` wrapper text.
  - `test_research_happy_path`: the fake model calls `update_plan`, `web_search` ×2, `write_note`, then `finish{report}`. The task is `succeeded`, the result is the report, and the events contain `plan`, `tool_call` ×2, `note` and a final `status` `succeeded`.
  - `test_stops_at_tool_call_limit`: `tool_calls=3`, so the 4th call is never made, the status is `stopped`, the error is `STOPPED_CALLS` formatted with 3, and the result is the finalise reply.
  - `test_stops_at_cost_limit`: the header reports $0.6 per turn with a $1.00 limit, so it stops before the 3rd turn.
  - `test_model_error_fails_keeping_notes`
  - `test_daily_cap_stops_with_partial`: the fake gateway returns 429 + `x-should-retry: false` with "Today's spend limit for deployed agents ($12.00) is reached. It resets at 00:00 UTC." The task is `stopped` with that sentence, the result holds the notes, and no retry happened.
  - `test_resumed_task_tools_narrowed`: a snapshot with `web_search` and `read_page`, and current `agent.yaml` tools with only `web_search`, so `read_page` isn't offered.
  - `test_empty_reply_retried_then_fails` (Review Focus 4)
  - `test_unknown_outcome_guard`: register a test-only tool with `repeatable=False`, simulate attempt 2, and check the tool isn't called and the outcome error is `UNKNOWN_OUTCOME`.
  - The existing drift test, `templates/test_vendored_tools.py`, must still pass with the new field.
- [ ] **Step 2: Run** and check they fail: `uv run pytest templates/task/tests/test_context.py templates/task/tests/test_research.py -q`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest templates -q` and `cd services/zerolag && uv run pytest -q -k tool`. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(task): research tasks with plan, notes and limits`.

### Task 7: The batch shape

**Files:**
- Modify: `templates/task/skeleton/app/workflows.py` (`batch_task`, `batch_item`)
- Test: `templates/task/tests/test_batch.py`

**Interfaces:**
- Consumes: Task 6's tool step and model turn step, reused for items with `step_key` prefix `item{index}:`.
- Produces:
  - **`batch_task(task_id)`** starts `batch_item(task_id, index)` child workflows on a DBOS queue named `items-{task_id}`, with `concurrency = item_concurrency`.
    - Before each start, it checks `stop_reason()`, the cancel flag and `expired`.
    - It waits for all items, then runs the optional `summary` step, then ends.
  - **`batch_item`** runs a short loop: the plan's tools plus `finish`, with no plan or notes tools, and context = item input plus instruction.
    - The item ends `succeeded` with the result, or `failed` with a sentence.
    - Its own time is limited by `item_time_s` (`"This item took longer than 5 minutes."`).
  - **Ending rules (spec §6.7):**
    - `succeeded` when every item was attempted.
    - `failed` with `ALL_ITEMS_FAILED` when every item failed.
    - On a limit or cancel: unstarted items become `skipped`; running items stop after their current step as `skipped`; the task ends `stopped` or `cancelled`.
  - **Input validation at creation** (used by Task 8): 1–1,000 items, each ≤ 16 KB as JSON, the whole input ≤ 2 MB. Over a cap: `InvalidInput` with a sentence naming the cap.

- [ ] **Step 1: Write the failing tests.**
  - `test_batch_all_succeed`: 5 items, `item_concurrency` 2. Assert no more than 2 items were `running` at once (from the fake model's concurrent-request counter).
  - `test_batch_some_fail_is_succeeded`: 2 of 5 fail, so the task is `succeeded` and the result lists the 2 failed items with sentences.
  - `test_batch_all_fail_is_failed`
  - `test_cancel_mid_batch_skips_rest`
  - `test_limit_mid_batch_skips_rest`
  - `test_item_time_limit`
  - `test_input_caps` (Review Focus 3): a 16 KB + 1 item is refused, 1,001 items are refused, and the error sentences are exact.
  - `test_summary_step_when_planned`
- [ ] **Step 2: Run** the tests and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests and check they pass.
- [ ] **Step 5: Commit** with `feat(task): batch tasks with per-item results`.

### Task 8: The REST tasks API

**Files:**
- Create: `templates/task/skeleton/app/tasks_api.py`
- Modify: `templates/task/skeleton/app/main.py` (wire `TaskStore`, `Durable`, the router, `recover()` before serving, auth as in `chat`)
- Test: `templates/task/tests/test_tasks_api.py`

**Interfaces:**
- Consumes: Tasks 3–7.
- Produces (all behind `AGENT_API_KEY`):
  - **`POST /v1/tasks`**
    - Body (strict JSON): `{input?: str, items?: list, instruction?: str, limits?: {time_minutes?, tool_calls?, cost_usd?}, webhook_url?: str}`. `input` is required for research and `items` for batch; the other one gives `400`.
    - Optional `Idempotency-Key` header, at most 255 characters.
    - Answers `202` with the task JSON. A repeated key with the same body gives `200` with the existing task; a different body gives `409` `IDEMPOTENCY_CONFLICT`.
    - `429` `TOO_MANY_QUEUED` when 100 or more tasks are queued. `503` `DRAINING` while shutting down.
  - **Task JSON:** `{id, status, shape, created_at, started_at, finished_at, usage: {tokens_in, tokens_out, cost_usd, tool_calls, running_s}, limits, progress: {items_done, items_total, plan_done, plan_total, last_note}, error, result}`. `result` is present only when terminal.
  - **`GET /v1/tasks/{id}`** answers `404` with a sentence when unknown.
  - **`GET /v1/tasks?status=&cursor=&limit=`** (limit 1–100, default 20) returns `{tasks, next_cursor}`.
  - **`GET /v1/tasks/{id}/items?cursor=&limit=`**
  - **`POST /v1/tasks/{id}/cancel`**
    - On a queued task: `cancelled` at once, and it never starts (Review Focus 1).
    - On a running task: `Durable.cancel` and status `cancelled` with `CANCELLED` once the workflow stops.
    - On a terminal task: no-op, `200` with the task.
  - **`GET /v1/tasks/{id}/events`**: `text/event-stream`.
    - Each event is `id: {seq}` / `event: {type}` / `data: {json}`. It honours `Last-Event-ID`, sends a `: keep-alive` comment every 15 s, and closes after the terminal `status` event.
    - It reads from `task_events`, polling every 0.5 s.
  - **`POST /v1/runs`** gives `400` `USE_TASKS`.
  - **Queueing:** at most `concurrency` tasks are `running`. Starting goes through a DBOS queue `tasks` with that concurrency, and the task row says `queued` until its workflow's first step sets `running`.
  - **`webhook_url`** is validated at creation (`BAD_WEBHOOK_URL`) with the public-address guard from Task 9.

- [ ] **Step 1: Write the failing tests.**
  - `test_start_poll_result` (research, fake model)
  - `test_idempotency_same_and_conflict`
  - `test_request_limits_can_only_lower`
  - `test_queue_full_429`: set the cap to 2 via a test hook, enqueue 3, and the 3rd gets `429` with the exact sentence.
  - `test_cancel_queued_never_starts` (Review Focus 1): with `concurrency=1`, the first task runs and the second is cancelled while queued. After the first finishes, the second is still `cancelled`, with no `running` event ever.
  - `test_events_stream_and_resume` (Review Focus 2):
    - read 3 events and disconnect;
    - reconnect with `Last-Event-ID: 3`, and the next event's id is 4;
    - over a full run, the seq values are 1..N with no duplicates;
    - also across a subprocess restart (harness): connect, kill -9, restart, reconnect with the last id, and get no gaps.
  - `test_runs_endpoint_refuses`
  - `test_auth_required`: no key gives 401 on every route.
- [ ] **Step 2: Run** the tests and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest templates/task -q`. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(task): async tasks API with SSE progress and cancel`.

### Task 9: Webhooks

**Files:**
- Create: `templates/task/skeleton/app/webhooks.py`
- Modify:
  - `workflows.py` adds the `deliver_webhook(task_id, event)` workflow, started when a task reaches a terminal status and a webhook URL is set.
  - `main.py`
- Test: `templates/task/tests/test_webhooks.py`

**Interfaces:**
- Produces:
  - `webhooks.sign(secret: str, msg_id: str, timestamp: int, body: bytes) -> str` (the `v1,<b64>` form)
  - `webhooks.verify(secret, headers: Mapping[str,str], body: bytes, *, tolerance_s=300, now=None) -> bool`
  - `webhooks.check_destination(url: str) -> None` raises `BadWebhookUrl(BAD_WEBHOOK_URL)`. It accepts `https` only, and the host must resolve to public addresses only, using `_shared/tools/web_safe.py`'s public-address check.
  - **`deliver_webhook` workflow:**
    - `webhook-id` = `f"{task_id}:{event}"`, which receivers use to drop duplicates.
    - Body: `{type: "task.<status>", task: {id, status, usage, error}, result_url: f"{public_url}/v1/tasks/{id}"}`.
    - Each attempt is a step that re-checks the destination (Review Focus 5), posts with a 10 s timeout and no redirects, and records a `WebhookDelivery` row.
    - It stops at the first 2xx. Otherwise `DBOS.sleep` (through the facade) follows the backoff, for 7 attempts in total.
  - **No `WEBHOOK_SECRET`:** a task with a `webhook_url` is refused at creation with `"This agent has no webhook secret set."`, which joins `app/messages.py`.

- [ ] **Step 1: Write the failing tests.**
  - `test_sign_matches_standard_webhooks_vector`: use the secret, message ID, timestamp, body and expected signature from the Standard Webhooks repository's own Python tests (`github.com/standard-webhooks/standard-webhooks`, `libraries/python/tests`). Copy the values from there into the test with a comment naming the source file. Never type them from memory.
  - `test_verify_rejects_old_timestamp`
  - `test_verify_accepts_rotated_secret_list`
  - `test_https_only_and_public_only`: `http://`, `https://127.0.0.1`, `https://10.0.0.5` and a host that resolves to private are each refused with the exact sentence. Use the injectable resolver.
  - `test_delivery_retries_then_succeeds`: the receiver answers 500, 500, then 200. Three attempts, recorded, with the injected sleep called with 30 then 120.
  - `test_redirect_not_followed`
  - `test_rebinding_checked_each_attempt` (Review Focus 5): the resolver returns public, then private on attempt 2, so attempt 2 is refused and recorded with no request sent.
  - `test_secret_required_for_webhook_tasks`
- [ ] **Step 2: Run** the tests and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests and check they pass.
- [ ] **Step 5: Commit** with `feat(task): signed webhooks with retries`.

### Task 10: MCP and A2A for tasks

**Files:**
- Create:
  - `templates/task/skeleton/app/mcp_server.py`
  - `templates/task/skeleton/app/a2a.py` (both adapted from `chat`'s)
- Test: `templates/task/tests/test_mcp_a2a.py`

**Interfaces:**
- **MCP tools:**
  - `start_task(input?: str, items?: list, instruction?: str) -> {task_id, status}`
  - `get_task(task_id) -> task JSON` (as REST)
  - `cancel_task(task_id) -> task JSON`
  - MCP tool errors are plain sentences.
- **A2A:**
  - The agent card declares `capabilities: streaming=True, push_notifications=True`.
  - `message/send` creates a task: text part → `input` (research); a data part `{items}` → batch. It returns an A2A `Task` in state `working`, with `id` = our task ID.
  - `tasks/get` maps statuses: `queued` → `submitted`; `running` → `working`; `succeeded` → `completed`; `failed`, `stopped` and `interrupted` → `failed`, with the sentence as the status message; `cancelled` → `canceled`. The result is an artifact when terminal.
  - `tasks/cancel` maps to ours.
  - `message/stream` emits `TaskStatusUpdateEvent` and `TaskArtifactUpdateEvent` from `task_events`.
  - Push-notification config sets the task's `webhook_url`, with the same validation.

- [ ] **Step 1: Write the failing tests.**
  - `test_mcp_start_get_cancel`
  - `test_a2a_card_capabilities`
  - `test_a2a_send_then_get_completed`
  - `test_a2a_stream_events`
  - `test_a2a_status_mapping` (every status)
  - `test_a2a_push_config_validates_url`
- [ ] **Step 2: Run** the tests and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest templates/task -q`. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(task): MCP and A2A task surfaces`.

### Task 11: The durability suite and replay corpus

**Files:**
- Create:
  - `templates/task/tests/durability/test_kill_points.py`
  - `templates/task/tests/durability/test_replay_corpus.py`
  - `templates/task/tests/durability/corpus/task@1.0/` (recorded DBOS system DB plus our DB snapshots and their manifest)
  - `templates/task/tests/durability/record_corpus.py` (a script that records the corpus; it isn't run as a test)
- Test: the two files above.

**Interfaces:**
- Consumes: the harness (Task 5), with a deterministic fake model that serves scripted replies keyed by `(task_id, turn index)` so replays get the same answers.

- [ ] **Step 1: Write the failing tests.** Each is parametrised over SQLite and Postgres, with Postgres when `ZEROLAG_TEST_POSTGRES_URL` is set.
  - **`test_kill_points[point]`**, with `point` in `{mid_model_step, mid_tool_step, between_items, during_finalise, during_webhook_delivery}`. Run a scripted research task, or batch for `between_items`, then `kill -9` at the point, detected from the fake model or tool's request log. Restart and assert:
    - the task ends `succeeded`;
    - every finished tool step ran exactly once (counted from the fake tool's per-step-key log);
    - the in-flight step ran at most twice;
    - the result equals an uninterrupted run's result.
  - **`test_cancel_race`:** cancel while a tool step is in flight. The task ends `cancelled`, and no step after it starts.
  - **`test_webhook_receiver_down_then_up`:** the receiver refuses for 2 attempts (backoff shrunk via the test hook), then accepts. Exactly one 2xx delivery, and the `webhook-id` is the same across attempts.
  - **`test_replay_corpus`:** for every recorded journal under `corpus/task@1.0/`, start the current template on a copy of the databases with `build: replay`, which forces the fork path. The task completes, and no recorded finished step re-runs.
- [ ] **Step 2: Record the corpus.** Run `uv run python templates/task/tests/durability/record_corpus.py`. It records 3 interrupted tasks (research mid-way, batch mid-way, research during finalise) and writes the manifest with the sha256 of each file. Commit the corpus.
- [ ] **Step 3: Run** `uv run pytest templates/task/tests/durability -q`. Expected: PASS. Mark the suite `@pytest.mark.durability`; it runs in `scripts/check`, and its total time must be under 3 minutes.
- [ ] **Step 4: Fix anything they find.** Fixes go in the module that owns the behaviour, each with its own regression test.
- [ ] **Step 5: Commit** with `test(task): kill points, cancel race, webhook retries, replay corpus`.

### Task 12: The standalone package

**Files:**
- Create:
  - `templates/task/skeleton/docker-compose.yml.j2`: `chat`'s, with the `agent-data` volume mounted at `/agent/data`, which holds `runs.db`, `tasks` and `dbos.sqlite`. `stop_grace_period: 30s`.
  - `templates/task/skeleton/README.md.j2`
  - `templates/task/skeleton/.env.example.j2`, which adds `WEBHOOK_SECRET=` with a comment: generate it with `python -c "import secrets,base64;print('whsec_'+base64.b64encode(secrets.token_bytes(24)).decode())"`.
- Modify: `scripts/check` (no change if the durability suite already runs under `pytest templates`).
- Test: `templates/task/tests/test_standalone.py`

**Interfaces:** `README.md.j2` documents:
- what the agent does (from the plan);
- the tasks API with curl for start, poll, stream and cancel;
- limits in words;
- webhooks, with a 10-line Python verify snippet using `hmac`/`base64` only;
- MCP and A2A;
- what survives a restart;
- that a running task finishes with the plan it started with.

- [ ] **Step 1: Write the failing tests.**
  - `test_compose_has_volume_and_grace`
  - `test_readme_mentions_every_endpoint`
  - `test_env_example_has_webhook_secret`
  - `test_docker_build_and_task` (opt-in with `ZEROLAG_DOCKER=1`): `docker compose up --build` on a rendered package with `MODEL_BASE_URL` pointing at the fake model on the host. Start a research task, `docker compose restart agent` mid-task, and the task completes. Use the project name `zl-tasktest-<random>` and always run `down -v` in a `finally`.
- [ ] **Step 2: Run** the tests and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/check`. Expected: `check passed`. Also run `ZEROLAG_DOCKER=1 uv run pytest templates/task/tests/test_standalone.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(task): standalone package with compose, README and webhook secret`.
