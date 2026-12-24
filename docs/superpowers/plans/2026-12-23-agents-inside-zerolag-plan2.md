# Agents inside Zerolag, plan 2: native task agents — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Task agents (research and batch jobs) run inside the Zerolag API on Zerolag's own DBOS, with their data in Zerolag's Postgres — deploy, Try, build checks, events, webhooks — keeping today's durability, and every existing integration unchanged.

**Architecture:** The task skeleton (`templates/task/skeleton/app/`) is ported into `services/zerolag/zerolag/agents/task/`. Its workflows and steps register with Zerolag's single DBOS instance (`assistant/runtime.launch`) instead of launching their own. The per-agent task app is served by plan 1's native router like chat/io; a streaming ASGI transport lets SSE (task events, A2A streaming) flow through the existing proxy and readers. Existing task containers move on redeploy as chat/io did in plan 1.

**Tech Stack:** Python 3.12, FastAPI, DBOS 3.7.0 (Zerolag's instance, Postgres system DB `zerolag_dbos`), SQLAlchemy async + Alembic, httpx/httpx2, a2a-sdk, pytest (+xdist).

**Spec:** `docs/superpowers/specs/2026-12-22-agents-inside-zerolag-design.md` (section "Task agents on Zerolag's DBOS", Plans item 2). Plan 1 follow-ups: `docs/superpowers/plans/2026-12-22-agents-inside-zerolag-plan1-followups.md`.

## Global Constraints

- Work in `.worktrees/agents-inside-zerolag-plan2` (branch `docs/agents-inside-zerolag-plan2`); merge `main` regularly. Migration `0083`; if `main` moves past it (Level 10 plan 5 takes `0083`–`0084`), renumber and fix `services/zerolag/tests/test_migrations.py`. Never rebuild or migrate the shared local `zerolag` stack; live checks use a side compose project with its own Postgres and ports and **no Docker socket** (pattern: `.superpowers` scratch override from plan 1, API 8001, Studio 3001).
- Public surface unchanged for task agents at `/agents/<slug>/…`: `POST /v1/tasks` (Idempotency-Key, 2 MB + 64 KB body, 202/200, 503 draining, 429 queue cap 100, 409 idempotency conflict), `GET /v1/tasks`, `GET /v1/tasks/{id}`, `GET /v1/tasks/{id}/items`, `POST /v1/tasks/{id}/cancel`, `GET /v1/tasks/{id}/events` (SSE, `Last-Event-ID`, 15 s keep-alive), `POST /v1/runs` → 400, MCP `start_task`/`get_task`/`cancel_task`, A2A card and `/a2a` (send, stream, get, list, cancel, subscribe, push config → webhook), Standard Webhooks signing with the same `whsec_` secret and headers. Any difference a caller can see is a bug.
- Durability kept: a task survives an API restart and resumes at its first unfinished step; a finished step never runs again; a non-repeatable tool call cut short ends `UNKNOWN_OUTCOME` instead of running twice; approval and browser waits poll durably and don't count against time limits or the 24 h expiry; webhooks retry 30 s, 2 min, 10 min, 1 h, 6 h, 24 h (7 attempts).
- Limits unchanged: defaults 30 min, 150 calls, $2, 300 s per item; ceilings 240 min, 1000 calls, $20; a request can only lower them; `concurrency` 1–10 (default 3), `item_concurrency` 1–8 (default 4); batch 1–1000 items, 16 KB each, 2 MB total.
- Agents require `ZEROLAG_SECRET_KEY` (same sentence as plan 1: `Agents need ZEROLAG_SECRET_KEY set.`). The webhook secret is stored sealed (`AgentRuntime.webhook_secret_sealed`), never plain; nothing secret in logs or errors.
- Models only through the gateway (agent/preview token, metered); tools through `call_tool_inprocess` or the in-process tool gateway; tool results untrusted (`neutralise`, `SYSTEM_SUFFIX` unchanged).
- Records `RUNTIME_VERSION` (bump to `"agents-2"`) on every task, and keeps `build_id` + `plan_snapshot` per task so a redeploy never changes a running task.
- New ceilings (settings, env-overridable), 429 with plain sentences: running tasks `agent_tasks_per_owner_max = 5`, `agent_tasks_max = 20`; running batch items `agent_items_max = 40` across all tasks. Queued tasks wait; they are not refused (the per-agent queue cap of 100 stays).
- Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Plan calls (decisions the design left to the builder)

- **No DBOS queues.** Zerolag uses none today and DBOS 3.7 has one `partition_concurrency` per queue (per-agent `concurrency`/`item_concurrency` vary). Tasks are admitted in SQL (like `start_job`): a task starts when its agent is under `concurrency` and the owner/global ceilings allow, else it stays `queued` and an admission tick (every 2 s, `register_tick`-style loop) starts it later. Batch items run as child workflows started by the parent in a window of `item_concurrency` (deterministic child ids `{task}:item{i}`), so recovery re-attaches to the same children.
- **Recovery** is DBOS's own (same `APP_VERSION = "zerolag-jobs-1"`), plus the template's rules kept as a startup pass: tasks over 24 h (waits excluded) end `interrupted`; errored workflows end `failed`; queued tasks without a workflow are admitted; webhook sweep for ended tasks without delivery. A change that breaks task workflows bumps `APP_VERSION`; unfinished tasks of an older version end `interrupted` with the template's sentence (no forking).
- **Restart from checkpoint** `restart_task(app, task_id)`: cancel the running workflow and fork it from its first unfinished step (`DBOS.fork_workflow_async`). It powers Try's "Simulate a restart" and the build checks' kill cases, so both keep proving durability without a subprocess.
- **Streaming:** a streaming ASGI transport (returns the response at `http.response.start`, body fed by a queue) replaces httpx's buffering `ASGITransport` for `app.state.native_http`; preview and activity event readers use `agents._http(app, name)` instead of `app.state.agent_http`.
- Tables are `native_task*` (plan 1's prefix), not the design's `agent_task*`.

## Review Focus

1. **API restart mid-task** (research mid-tool, batch between items, during finalise, during webhook delivery): the task resumes, no finished step re-runs, no duplicate non-repeatable call, events stay gapless (Task 4 and Task 5 tests, by shutting down and relaunching DBOS in-process).
2. **Many agents at once**: 30 tasks across 8 owners — no owner exceeds 5 running, total ≤ 20, items ≤ 40, queued ones start when slots free, and the Studio stays responsive (Task 3 and Task 12 tests).
3. **A long event stream through the proxy**: events arrive as they happen (not at the end), keep-alives every 15 s keep it open, a client disconnect frees the stream slot (Task 8 test).
4. **Redeploy of an existing task container with running tasks**: running tasks finish or end `interrupted` within the bound, their history and the webhook secret move, receivers verify the next webhook with the old secret (Task 9 test).
5. **Webhook to a private address or redirect**: refused exactly as today (public https on 443 only, pinned IP, no redirects) — the port keeps `check_destination` and `post` behaviour (Task 6 test).

---

### Task 1: Tables, columns and settings (migration 0083)

**Files:**
- Modify: `services/zerolag/zerolag/agents/models.py`, `services/zerolag/zerolag/runtime/models.py` (AgentRuntime), `services/zerolag/zerolag/config.py`, `services/zerolag/zerolag/agents/version.py`
- Create: `services/zerolag/migrations/versions/0083_native_tasks.py`
- Test: `services/zerolag/tests/agents/test_task_models.py`, `services/zerolag/tests/test_migrations.py`

**Interfaces:**
- Produces, each with plan 1's scope columns (`project_id` FK cascade, `env` CHECK in `ENVS`, `session`) and the template's columns (`templates/task/skeleton/app/taskstore.py:87-180`), plus `build_id`, `runtime_version` on tasks:
  `NativeTask` `native_tasks` (unique `(project_id, env, session, id)`, unique `(project_id, env, session, idempotency_key)`), `NativeTaskEvent` `native_task_events` (unique `(task_pk, seq)`, `(task_pk, key)`), `NativeTaskItem` `native_task_items`, `NativeTaskTurn` `native_task_turns` (unique `(task_pk, step_key)`), `NativeTaskNote` `native_task_notes`, `NativeWebhookDelivery` `native_webhook_deliveries`. Child tables reference the task's surrogate `seq` (`task_pk`) with ON DELETE CASCADE.
- `AgentRuntime.webhook_secret_sealed: str | None`.
- Settings: `agent_tasks_per_owner_max: int = 5`, `agent_tasks_max: int = 20`, `agent_items_max: int = 40`; `RUNTIME_VERSION = "agents-2"`.
- Partial index `WHERE env <> 'deployed'` on `native_tasks` like plan 1's temp-env indexes.

- [ ] **Step 1: Write failing tests** `test_task_tables_round_trip`, `test_event_seq_and_key_unique`, `test_task_rows_go_with_the_project`, `test_idempotency_key_unique_per_scope`; head assertion `0083`.
- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/agents/test_task_models.py tests/test_migrations.py -v` — FAIL.
- [ ] **Step 3: Implement** models, columns, settings, migration (`revision "0083"`, `down_revision "0082"`).
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): tables for native task agents`

### Task 2: The task store

**Files:**
- Create: `services/zerolag/zerolag/agents/task/__init__.py`, `agents/task/store.py`
- Test: `services/zerolag/tests/agents/task/test_store.py` (port of `templates/task/tests/test_taskstore.py`)

**Interfaces:**
- `TaskStore(sessionmaker, scope: AgentScope, build_id: str | None)` with every public method of the template's `TaskStore` (`taskstore.py:216-836`) — same names, signatures and return shapes — on the `native_task*` tables, every query scoped; `create` also stamps `build_id` and `RUNTIME_VERSION`. No `create_all`. `append_event` keeps the gapless `event_seq` + key dedupe + "nothing after `status:end`" in one transaction (Postgres row lock on the task row).
- Module constants unchanged: `TERMINAL`, `ITEM_DONE`, `MAX_NOTE_CHARS = 2000`, `MAX_NOTES = 200`, `END_KEY = "status:end"`, `IdempotencyConflict`, `NoteLimit`, `TaskUsage`.
- `async def delete_task_scope(sessionmaker, scope) -> None` (refuses `deployed`), used by Try/check cleanup.

- [ ] **Step 1: Port the tests** (drop SQLite-only and old-DB-column tests); add `test_tasks_kept_apart_by_scope` and `test_gapless_seq_under_concurrency_postgres`.
- [ ] **Step 2: Run** `uv run pytest tests/agents/task/test_store.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): a scoped task store in Postgres`

### Task 3: Durable runtime on Zerolag's DBOS, admission and restart

**Files:**
- Create: `services/zerolag/zerolag/agents/task/durable.py`, `agents/task/admission.py`
- Modify: `services/zerolag/zerolag/assistant/runtime.py` (`launch`: register extra workflows/steps from a registry before `DBOS.launch()`), `services/zerolag/zerolag/app.py` (start admission loop after jobs)
- Test: `services/zerolag/tests/agents/task/test_durable.py`, `tests/agents/task/test_admission.py`

**Interfaces:**
- `assistant/runtime.py`: `register_workflow(name: str, fn) -> None` and `register_step(name: str, fn) -> None` — collected into module dicts and wrapped in `launch()` exactly like `_STEPS`/`WORKFLOW` (fresh wrappers, `_copy_names`), so they're known before `DBOS.launch()` and recovered. Names prefixed `agents.task.`.
- `agents/task/durable.py`: decorators `workflow` and `step` (record into the runtime registries; `step` outside a workflow just runs the function, as the template does), `current_attempt() -> int`, `sleep(seconds) -> None` (DBOS durable sleep; test hook), `run_children(workflow_name, task_id, count, window) -> None` (deterministic child ids `{task_id}:item{i}`, at most `window` running), `start(app, ctx, task_id, workflow_name) -> str`, `cancel(app, task_id)`, `restart_task(app, task_id) -> bool` (cancel + `fork_workflow_async` from first unfinished step; False if already ended), `recover(app) -> RecoverReport` (rules in Plan calls), `start_webhook(app, ctx, task_id, event)` (workflow id `{task_id}:webhook:{event}`, started outside step context as the template does).
- `TaskCtx` (per task: `store`, `model`, `tools`, `config`, `scope`, `public_url`, `webhook_secret`) resolved inside steps by `task_ctx(app, task_id) -> TaskCtx` from the task row (scope, build_id → `AgentConfig`, sealed token/secret) — workflow arguments stay small (`task_id` only).
- `admission.py`: `admit(app) -> int` starts queued tasks within per-agent `concurrency`, per-owner `agent_tasks_per_owner_max`, global `agent_tasks_max`; `run_admission(app)` loop every 2 s while DBOS runs; items window also honours `agent_items_max`.

- [ ] **Step 1: Write failing tests** (port `templates/task/tests/test_durable.py` where it isn't container-specific): `test_task_resumes_after_relaunch` (shutdown + relaunch DBOS in-process mid-workflow; finished steps not re-run), `test_restart_task_forks_from_first_unfinished_step`, `test_expired_task_interrupted_on_recover`, `test_errored_workflow_ends_failed`, `test_old_app_version_ends_interrupted`, `test_webhook_sweep_starts_missing_delivery`; admission: `test_agent_concurrency_respected`, `test_owner_and_global_task_ceilings`, `test_queued_task_starts_when_slot_frees`, `test_items_window_and_global_items_cap`, `test_thirty_tasks_eight_owners` (Review Focus 2).
- [ ] **Step 2: Run** `uv run pytest tests/agents/task/test_durable.py tests/agents/task/test_admission.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_assistant*.py tests/test_employee*.py` (Zerolag's own jobs still launch and recover) — PASS.
- [ ] **Step 5: Commit** `feat(agents): task agents run on Zerolag's DBOS`

### Task 4: Research workflow

**Files:**
- Create: `agents/task/workflows.py`, `agents/task/limits.py`, `agents/task/context.py`, `agents/task/internal_tools.py`, `agents/task/retry.py`, `agents/task/messages.py`
- Test: port `templates/task/tests/{test_research,test_limits,test_context,test_model_retry}.py` and `golden/` into `tests/agents/task/`

**Interfaces:**
- Ports of the template modules with behaviour unchanged (constants, sentences, `MAX_CALLS_PER_TURN = 12`, `APPROVAL_POLL_S = 30`, `BROWSER_POLL_S = 15`, `CONTEXT_VERSION = 2`, `MODEL_ATTEMPTS = 5`), using plan 1's `agents/model.py` (with `max_retries=0`) and `agents/tools.py` `ToolAdapter.invoke`; non-repeatable tools via `zerolag.tools.registry.REGISTRY[name].repeatable`; workflow `agents.task.research_task(task_id)` and its steps registered via Task 3's decorators.

- [ ] **Step 1: Port the tests** to an in-process fixture `make_native_task_agent(...)` (fake model/gateway from `tests/agents/fakes.py`); add `test_restart_mid_tool_no_duplicate_call` and `test_restart_during_finalise` (Review Focus 1).
- [ ] **Step 2: Run** `uv run pytest tests/agents/task -k "research or limits or context or retry" -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS (goldens unchanged).
- [ ] **Step 5: Commit** `feat(agents): research tasks inside Zerolag`

### Task 5: Batch workflow

**Files:**
- Create: `agents/task/batch.py`, `agents/task/batch_input.py`
- Test: port `templates/task/tests/test_batch.py` into `tests/agents/task/test_batch.py`

**Interfaces:** `agents.task.batch_task(task_id)` and `agents.task.batch_item(task_id, index)` workflows, steps as the template (`batch.py:60-303`), items via `durable.run_children(..., window=item_concurrency)`.

- [ ] **Step 1: Port the tests**; add `test_restart_between_items` (Review Focus 1) and `test_item_window_respects_item_concurrency`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): batch tasks inside Zerolag`

### Task 6: Webhooks

**Files:**
- Create: `agents/task/webhooks.py`
- Modify: `agents/task/workflows.py` (`deliver_webhook`, `webhook_attempt`)
- Test: port `templates/task/tests/test_webhooks.py` into `tests/agents/task/test_webhooks.py`

**Interfaces:** `sign`, `verify`, `check_destination`, `body_of`, `post` unchanged in behaviour, using `zerolag.tools.public_fetch` (the source the template copies); the secret comes from `TaskCtx.webhook_secret` (unsealed per call, never logged); deliveries recorded in `native_webhook_deliveries`.

- [ ] **Step 1: Port the tests**; add `test_private_address_and_redirect_refused` (Review Focus 5) and `test_restart_during_delivery_no_double_send`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): task webhooks inside Zerolag`

### Task 7: The task agent app (REST, events, MCP, A2A)

**Files:**
- Create: `agents/task/service.py`, `agents/task/api.py`, `agents/task/events_api.py`, `agents/task/mcp_server.py`, `agents/task/a2a.py`
- Modify: `agents/config.py` (accept `task`: `NATIVE_TEMPLATES = ("chat", "io", "task")`, task settings from agent.yaml into `AgentConfig.task`), `agents/app.py` (`create_agent_app` mounts the task app for `template == "task"`)
- Test: port `templates/task/tests/{test_tasks_api,test_mcp_a2a,test_skills,test_scaffold}.py` into `tests/agents/task/`

**Interfaces:** routes and shapes exactly as the template (`tasks_api.py`, `events_api.py`, `mcp_server.py`, `a2a.py` incl. streaming and push config → webhook); `create_task` uses Task 3's admission (queued → admitted), refusing 503 only while the API drains and 429 at 100 queued per agent; SSE `iter_events` unchanged (`KEEPALIVE_S = 15`, `POLL_S = 0.5`, `HIDDEN = {"marker"}`).

- [ ] **Step 1: Port the tests** (SSE tests through the router with Task 8's transport once it lands; until then call the app directly).
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): the task agent app inside Zerolag`

### Task 8: Streaming through the router

**Files:**
- Create: `agents/streaming.py`
- Modify: `services/zerolag/zerolag/app.py` (`native_http` uses it), `runtime/preview.py` (`preview_task_events` via `agents._http`), `runtime/activity.py` (`_read_events` via `agents._http`), `agents/router.py` (task paths: `POST /v1/tasks` and A2A sends counted per Task 3's admission, not the run ceilings)
- Test: `tests/agents/test_streaming.py`

**Interfaces:** `class StreamingASGITransport(httpx.AsyncBaseTransport)` — `handle_async_request` returns once `http.response.start` arrives, body as an async byte stream fed by the app's `http.response.body` messages; client close cancels the app task. Same class for `httpx2` if `native_http`'s callers need it.

- [ ] **Step 1: Write failing tests** `test_events_arrive_while_task_runs` (first event before the task ends), `test_keepalive_keeps_stream_open`, `test_disconnect_frees_stream_slot` (Review Focus 3), `test_finite_responses_unchanged` (plan 1's chat/io tests still pass).
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/agents tests/test_runtime_proxy*.py tests/test_activity*.py` — PASS.
- [ ] **Step 5: Commit** `feat(agents): stream task events through the native router`

### Task 9: Deploy task agents natively; move existing task containers

**Files:**
- Modify: `runtime/deploy.py` (task builds take the native path; webhook secret sealed into `webhook_secret_sealed`, read back from it, and from the old container's env on the move; rotate route no longer restarts anything), `agents/legacy.py` (also read `tasks.db`: tasks, events, items, turns, notes, deliveries; running tasks handled as below), `agents/target.py` (`env` includes `WEBHOOK_SECRET` for native task agents), `agents/router.py` (`deployed_row` serves task agents too)
- Test: `tests/agents/task/test_deploy.py`, `tests/agents/task/test_legacy.py`; update `tests/test_runtime_deploy.py` task-container cases

**Interfaces:** on redeploy of a task container: stop new tasks there (it answers 503 draining), wait up to `MOVE_WAIT_S = 300` for running tasks, then copy `tasks.db` (finished tasks as they are; still-running ones end `interrupted` with `INTERRUPTED_UPDATE` and their webhook fires once from the native side) and the webhook secret, then switch as plan 1. Failure keeps the container serving (plan 1's `LegacyUnreadable` sentence).

- [ ] **Step 1: Write failing tests** `test_task_deploy_is_native_and_instant`, `test_webhook_secret_sealed_and_kept_on_redeploy`, `test_rotate_secret_takes_effect_without_restart`, `test_task_container_moves_with_history_and_secret` (Review Focus 4: receiver verifies the next webhook with the old secret), `test_running_task_waits_then_interrupted`, `test_move_failure_keeps_container`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_runtime_deploy.py tests/test_versions.py` — PASS.
- [ ] **Step 5: Commit** `feat(deploy): task agents deploy inside Zerolag`

### Task 10: Try sessions for task agents

**Files:**
- Modify: `runtime/preview.py` (task builds take `_start_native`; `restart_preview` for native task sessions calls `restart_task` on its running tasks; session end cancels its tasks and deletes the scope), `apps/studio/components/studio/project-deploy.tsx` (rotate dialog copy: the new secret takes effect at once)
- Test: `tests/agents/task/test_preview.py`; update `tests/test_runtime_preview*.py` task cases; Studio test for the dialog copy

**Interfaces:** Studio routes and JSON unchanged; "Simulate a restart" keeps working (now `restart_task` per running task).

- [ ] **Step 1: Write failing tests** `test_try_task_native`, `test_simulate_restart_resumes_from_checkpoint`, `test_try_end_cancels_and_deletes`, `test_coeditor_try_task_own_session` (Level 10 2c rule).
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus preview tests and `scripts/check ui` — PASS.
- [ ] **Step 5: Commit** `feat(preview): task Try sessions inside Zerolag`

### Task 11: Build checks for task agents

**Files:**
- Modify: `generate/build.py` (task builds use the native runner), `generate/runner.py` (task cases on the native app in a check scope; kill cases via `restart_task`)
- Delete: `generate/task_runner.py`, `generate/gateway_relay.py` and their tests (after moving any still-relevant assertions)
- Test: `tests/agents/task/test_checks.py`; update `tests/test_generate*.py`

**Interfaces:** `run_task_cases` keeps its signature and results; `case.kill_after_events` now restarts the task from its checkpoint and asserts `redid()` as today.

- [ ] **Step 1: Write failing tests** `test_task_build_check_runs_native`, `test_kill_case_restarts_from_checkpoint`, `test_check_task_rows_removed`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `tests/test_generate*.py tests/test_versions*.py` — PASS.
- [ ] **Step 5: Commit** `feat(agents): task build checks inside Zerolag`

### Task 12: Shutdown, pool, docs

**Files:**
- Modify: `services/zerolag/Dockerfile` (`--timeout-graceful-shutdown 20`), `docker-compose.yml` and `docker-compose.coolify.yml` (api `stop_grace_period: 30s`), `services/zerolag/zerolag/db.py` (engine `pool_size=20, max_overflow=20`, settings-driven), `docs/deploy-coolify.md` (no replicas or rolling updates; graceful stop), `docs/guide.md` (task agents run inside Zerolag), `CLAUDE.md` (Docker hard rule: no agent runs as a container after plan 2 except legacy ones awaiting their move; RUNTIME_VERSION agents-2 → run the release check), `docs/agent-builder-capability-levels.md` if it mentions task containers
- Test: `tests/test_compose_files.py` (or the existing coolify compose test) asserts the grace settings; `tests/agents/task/test_shutdown.py` `test_drain_finishes_steps_then_resumes`

- [ ] **Step 1: Write failing tests.**
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `chore: graceful shutdown, pool size and docs for native task agents`

### Task 13: Whole-branch check and live check

- [ ] **Step 1:** `scripts/check` (testdb up; Node 24 for the Studio half) — all green; flaky failures re-run alone and recorded.
- [ ] **Step 2: Live check on a side stack** (own Postgres, API 8001, Studio 3001, no Docker socket; test account and token as in plan 1): build a research task agent and a batch agent through `/v1`, start tasks, stream events through `/agents/<slug>/v1/tasks/{id}/events` and see them arrive live, restart the side API mid-task and see it resume, receive a signed webhook on a local test receiver reachable over https (or a public echo service the owner approves), cancel a task, Try with "Simulate a restart".
- [ ] **Step 3:** `uv run python -m zerolag.agents.release_check --yes` on the side stack — exit 0.
- [ ] **Step 4: Commit** any fixes: `test: task agents are native everywhere`
