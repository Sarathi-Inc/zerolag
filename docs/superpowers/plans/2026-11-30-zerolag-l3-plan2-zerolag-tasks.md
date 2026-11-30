# Zerolag Level 3, plan 2 — Zerolag for tasks — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Zerolag plans, builds, tests, previews, deploys, meters and serves `task@1.0` agents. The `task@1.0` template itself is done (plan 1, on `main`).

**Architecture:** Everything is on the service side, in `services/zerolag/zerolag/`.
- **Planning:** the plan model (`builder/prd.py`) gains a `task` section, and the builder learns when to choose it.
- **Building:** `task` builds run their test cases against the agent started as a **local subprocess**, which reaches Zerolag's gateway through a small in-process HTTP relay. This means a test can `kill -9` the agent and restart it.
- **Running:** the gateway, tool gateway, tokens, preview, deploy, public proxy and Activity learn about long-running agents: higher limits, live progress (SSE) passed through, a webhook secret, a longer stop timeout, and a cost header.
- **Studio** is plan 3.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async, Alembic, httpx/httpx2, uvicorn, pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-zerolag-level3-design.md`. Read §6.7, §6.10 and §6.11, and §6.3 for template versions. The template's own behaviour is in `templates/task/skeleton/README.md.j2` and `templates/task/skeleton/app/`, and is not changed here.

## Global Constraints

- **Open source only.** No new dependencies except `dbos==3.7.0`, which is added to `services/zerolag/pyproject.toml`. Zerolag must import and render `task` packages in-process, exactly as it already does for `chat` and `io`.
- **The daily cap is user decided (2026-11-29).**
  - The default `default_daily_cap_usd` goes from `5.00` to **`20.00`**.
  - It is still overridden by `ZEROLAG_DAILY_CAP_USD`, and the agents' share stays `0.60`.
- **The gateway cost header:** `x-zerolag-cost-usd`, a decimal string, on every metered, **non-streamed** model response, for any token purpose.
- **Limits for `task` agents** come from the plan, `task.limits`:
  - defaults: `timeMinutes` 30, `toolCalls` 150, `costUsd` 2.00;
  - maximums: 240, 1000 and 20.00;
  - `concurrency`: default 3, maximum 10;
  - `itemConcurrency`: default 4, maximum 8.
- **Gateway rate limits.** Model calls per minute per agent: 300 for `task` agents, 60 for others. Tool calls per minute: 600 for `task` agents, 120 for others. The per-run tool cap is the token's `max_tool_calls`, or 10 when it is null.
- **Build limits.** `task` builds: build timeout 30 min, 10 min per case, builder/preview token TTL ≥ 35 min. Quick builds keep 15 min and 150 s.
- **Preview.** A `task` preview's time limit is capped at 15 min: the preview proxy clamps `limits.time_minutes`.
- **Deploy.** `WEBHOOK_SECRET` is `whsec_` + base64 of 24 random bytes. Deployed `task` containers stop with a timeout of 30 s.
- **Template versions** become `"1.0"` for `chat`, `io` and `task`. Stamps read `<name>@1.0`. Existing stamps `chat@1` and `io@1` mean `1.0`.
- **Builds and Docker.** A build never needs Docker. Docker is used only for preview and deploy, as today.
- **Copy rules:** "Zerolag" in user text; plain sentences; no keys, URLs or headers in errors. Tool results are untrusted data in every prompt.
- **Commits:** Conventional Commits ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Work on branch `feat/l3-zerolag-tasks` in `.worktrees/`.
- **Checks:** `scripts/check` must pass. Service tests use `ZEROLAG_TEST_DATABASE_URL` (another session may use `zerolag_test`, so use `zerolag_test_evals` if it is busy). `ZEROLAG_LIVE=1` tests are opt-in.

## Review Focus

1. **A live progress stream through the public proxy that stays open for an hour.** It must not hit the 150 s proxy timeout, and it must not use up the agent's 20 in-flight request slots. Pinned in Task 9.
2. **A `task` build whose agent never resumes after the kill.** For example, the subprocess fails to restart. The build ends with a plain sentence ("The agent didn't come back after a restart."), not a hang until the 30-min timeout. Pinned in Task 7.
3. **A plan with `template: task` but no `task` section, or a `task` section on a `chat` plan.** It is refused at plan validation with a sentence, not at build time. Pinned in Task 4.
4. **Redeploying a `task` agent while it runs tasks.** It keeps the same `WEBHOOK_SECRET`, `AGENT_API_KEY` and data volume, so running tasks resume and webhooks still verify. Pinned in Task 9.
5. **The daily cap reached mid-build.** A `task` build's test spend stops with the existing cap sentence, not a resume-test failure. Pinned in Task 7.

---

### Task 1: The $20 cap and the gateway cost header

**Files:**
- Modify: `services/zerolag/zerolag/config.py`, `services/zerolag/zerolag/proxy/routes.py` (the non-stream metered path; read `proxy/metered.py` / `metering.py` for where the cost is computed), `.env.example`, `README.md` (the Usage section)
- Test: `services/zerolag/tests/test_config.py`, `services/zerolag/tests/test_proxy.py`

- [ ] **Step 1: Write the failing tests.**
  - `test_default_daily_cap_is_20`: `Settings().default_daily_cap_usd == Decimal("20.00")`.
  - `test_metered_response_has_cost_header`: a non-streamed gateway call answers with an `x-zerolag-cost-usd` header that equals the recorded `UsageEvent.cost_usd`, as a string (for example `"0.004380"`).
  - `test_streamed_response_has_no_cost_header`
  - `test_refusal_has_no_cost_header` (a 429 cap refusal).
- [ ] **Step 2: Run them** and check they fail: `cd services/zerolag && uv run pytest tests/test_config.py tests/test_proxy.py -q`.
- [ ] **Step 3: Implement.** The header is the cost string of the recorded usage event, set after metering.
- [ ] **Step 4: Run them** and check they pass. Then run the full service suite once.
- [ ] **Step 5: Commit** with `feat(gateway): $20 default daily cap; cost header on metered responses`.

### Task 2: Token limits for long-running agents

**Files:**
- Create: `services/zerolag/migrations/versions/0010_task_tokens.py`
- Modify: `proxy/tokens.py` (the ModelToken model, `issue_token`), `tools/routes.py` (`RUN_LIMIT`, `MINUTE_LIMIT`), `proxy/routes.py` and `proxy/limits.py` (the model RPM check), `config.py`
- Test: `tests/test_tools_gateway.py`, `tests/test_proxy.py`, `tests/test_model_tokens.py`, `tests/test_migrations.py`

**Interfaces:**
- Produces:
  - `model_tokens.max_tool_calls: int | None` and `model_tokens.long_running: bool` (default false).
  - `issue_token(..., max_tool_calls: int | None = None, long_running: bool = False)`.
  - Settings `task_rpm_limit: int = 300` and `task_tool_rpm_limit: int = 600`.

- [ ] **Step 1: Write the failing tests.**
  - `test_run_cap_follows_token`: a token with `max_tool_calls=150` allows call 11 and refuses call 151 with `"This run has used its 150 tool calls."`. A token with null keeps 10.
  - `test_task_tokens_get_higher_minute_limits`: `long_running` tokens allow 300 model calls per minute and 600 tool calls per minute; the others keep 60 and 120.
  - The migration test: upgrade and downgrade round-trip, and existing rows get `max_tool_calls NULL`, `long_running false`.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.** `RUN_USED_UP` becomes a function of the cap.
- [ ] **Step 4: Run** the service suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(tokens): per-token tool cap and higher limits for long-running agents`.

### Task 3: Render `task` packages; template versions 1.0

**Files:**
- Modify:
  - `services/zerolag/pyproject.toml` (`dbos==3.7.0`), `uv.lock`
  - `generate/templates.py`: `context()` adds `build` and `model_prices`
  - `templates/chat/template.yaml`, `templates/io/template.yaml`: `version: "1.0"`
  - any service code or tests that read the stamp or the version (grep `@1`, `template.version`, `test_screen`)
- Test: `tests/test_generate_static.py` (or a new `tests/test_templates_task.py`), `templates/test_shared_files.py` (still passes)

**Interfaces:**
- Produces:
  - `templates.context(prd, *, build_id: str = "local") -> dict`. It now carries `build` (the build ID) and `model_prices: {input_per_mtok, output_per_mtok} | None`, taken from `config/models.yaml` for `prd.model_tier.model_id`.
  - `templates.render(prd, slots, *, build_id: str = "local")`
  - `templates.template_version(name) -> str` (for example `"1.0"`)
  - `templates.stamp_version(stamp: str) -> str`, which maps `chat@1` to `"1.0"`.

- [ ] **Step 1: Write the failing tests.**
  - `test_renders_a_task_package`: render a `task` PRD (Task 4's fixture, or a dict passed through the same path). The files include `app/durable.py`. `agent.yaml` has `template: task@1.0`, `build: <build id>` and `prices` equal to the catalog's prices, and its `task` section matches the plan. The package imports, and `/health` answers 200 in-process.
  - `test_chat_and_io_stamp_1_0`: the rendered `agent.yaml` `template` is `chat@1.0` / `io@1.0`.
  - `test_stamp_version_reads_old_stamps`: `stamp_version("chat@1") == "1.0"`.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.** Build callers pass the build ID; render a preview with the build ID it runs.
- [ ] **Step 4: Run** `uv run pytest templates -q` and the service suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(generate): render task packages; templates at version 1.0`.

### Task 4: The plan's `task` section

**Files:**
- Modify: `builder/prd.py`; the PRD JSON schema the builder model sees (find where `Prd` is turned into the builder tool schema in `builder/tools.py`); `builder/prompt.py` (plan wording only)
- Test: `tests/test_prd.py`

**Interfaces:**
- Produces:
  - `Prd.template: Literal["chat", "io", "task"]`
  - `TaskLimits(time_minutes: int = 30, tool_calls: int = 150, cost_usd: float = 2.0)`, with bounds 1–240, 1–1000 and 0.01–20.00.
  - `TaskPlan(shape: Literal["research","batch"], limits: TaskLimits, concurrency: int = 3 (1–10), item_concurrency: int = 4 (1–8), summary: bool = False)`
  - `Prd.task: TaskPlan | None = None`
  - `task_words(plan: TaskPlan) -> list[str]`, returning plain lines for the plan panel. Example: `["Works on long tasks: research, writes a report", "Stops after 30 minutes, 150 searches/reads or $2.00, whichever comes first", "Tells you when it's done (webhook)"]`. For batch: `"Works through a list, one item at a time (up to 4 at once)"`.
  - `diff_fields` includes `"task"`.
- **Validation rules:**
  - `template == "task"` requires `task`, with `"A long-running agent needs its task settings."`
  - Any other template with `task` set is refused with `"Only a long-running agent has task settings."`
  - A `task` plan's `tools` must not be empty when `shape == "research"`, with `"A research task needs at least one tool."`

- [ ] **Step 1: Write the failing tests.** Each validation rule gets its exact sentence (Review Focus 3). Also test defaults, bounds, `task_words` for both shapes, and that `diff_fields` notices a limits change.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the service suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(builder): plans for long-running agents`.

### Task 5: The builder chooses `task`; capabilities and evals

**Files:**
- Modify: `builder/capabilities.py`, `builder/prompt.py`, `services/zerolag/evals/builder_cases.yaml`, `docs/agent-builder-capability-levels.md` (mark Level 3 built), root `CLAUDE.md` (the Levels line)
- Test: `tests/test_capabilities.py`, `tests/test_builder_loop.py` (the prompt text), `tests/test_eval_*` (the cases file loads)

- [ ] **Step 1: Write the failing tests.**
  - `CAN_BUILD` mentions long research and batch tasks, "up to 4 hours, with progress, stop and webhooks".
  - `NOT_YET` no longer lists "Long-running tasks", but still lists schedules, approvals, documents, memory, teams and browser.
  - The builder prompt contains the rule for choosing `task` (spec §6.10): clearly long or many; deep research; a report on many companies; "for each of these N…"; anything that can't finish in about 2 minutes or 10 tool calls. Short questions stay `chat`/`io`.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.** Add 8 eval cases with `expect` fields matching the existing case schema:
  - `deep-research` → task/research
  - `company-batch` → task/batch
  - `url-batch` → task/batch
  - `quick-question-stays-chat` → not task
  - `one-shot-summary-stays-io` → not task
  - three declines: `daily-schedule-task`, `approval-before-send`, `email-each-result`

  If the eval `Expect` model has no `template` field, add `template: Literal[...] | None` to it, with a scoring test.
- [ ] **Step 4: Run** the service suite. Optionally, at about $1, run `uv run python -m zerolag.evals.run --only deep-research,company-batch,url-batch,quick-question-stays-chat,one-shot-summary-stays-io` and record the result in `services/zerolag/evals/BASELINE.md`.
- [ ] **Step 5: Commit** with `feat(builder): choose long-running agents; Level 3 capabilities`.

### Task 6: Test cases for `task` agents

**Files:**
- Modify: `generate/cases.py`, `generate/checks.py` (the `_cases` static check); the builder's build-stage instructions about writing `tests/cases.yaml` (find them in `generate/build.py` / `builder/prompt.py`)
- Test: `tests/test_generate_static.py`, a new `tests/test_task_cases.py`

**Interfaces:**
- Produces, as a case shape used only by `task` plans:

  ```yaml
  - example: 0
    task: {input: "…"}            # research; or {items: [...], instruction: "…"} for batch
    limits: {time_minutes: 5, tool_calls: 20, cost_usd: 0.30}   # optional; may only lower the plan's
    expect: succeeded             # succeeded | stopped | cancelled
    kill_after_events: 3          # optional: kill -9 the agent after this many task events, restart it
    cancel_after_events: 2        # optional, exclusive with kill_after_events
    checks: [...]                 # the existing content and tool checks, applied to the result text (batch: the result JSON)
  ```

  - `parse_cases(text, tools, template="task")` returns `TaskCase` objects.
  - `evaluate_task(case, task_json, tool_trace) -> list[str]` returns plain failure sentences.
- **Rules:**
  - A `task` plan's cases must include at least one case with `kill_after_events` (the resume check) and at most 5 cases.
  - Every case's limits must be ≤ 10 min, ≤ 40 tool calls and ≤ $0.50, so a build stays at about $1.
  - Batch case items: 2–5.

- [ ] **Step 1: Write the failing tests.**
  - Parse both shapes.
  - Refuse a plan with no kill case: `"A long-running agent's tests need one case that restarts it (kill_after_events)."`
  - Refuse limits over the case caps, and `kill_after_events` together with `cancel_after_events`.
  - `evaluate_task` handles the expected status, a status mismatch (`"The task ended stopped, expected succeeded."`) and content checks on the result.
  - The static check runs these rules for `task` packages only.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the service suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(generate): test cases for long-running agents`.

### Task 7: The task build runner (subprocess, kill and resume)

**Files:**
- Create:
  - `generate/gateway_relay.py`: a local HTTP listener on `127.0.0.1:0` that forwards `/gateway/*` and `/tools/*` to the Zerolag app in-process through ASGITransport. It streams responses through, and has `start() -> str` (the base URL) and `stop()`.
  - `generate/task_runner.py`
- Modify: `generate/build.py` (choose the runner by template; `task` build timeouts; token TTLs per Global Constraints), `proxy/tokens.py` (TTL by purpose and template), `generate/runner.py` (shared helpers only, no behaviour change for quick builds)
- Test: `tests/test_generate_task_runner.py`, `tests/test_generate_build.py`

**Interfaces:**
- Consumes:
  - Task 2's `issue_token(..., max_tool_calls, long_running=True)`
  - Task 3's `render(..., build_id=...)`
  - Task 6's `TaskCase` and `evaluate_task`
- Produces: `task_runner.run_task_cases(app, owner_id, files, cases, on_case, on_started=None, project_id=None, tools=()) -> list[CaseResult]`. It raises the same `StartFailed`, `CapReached` and `SearchUnavailable` as `runner.run_cases`.
- **Behaviour:**
  - Write the package to a temp dir with its own `data/` dir.
  - Start it with `sys.executable -m uvicorn --factory app.main:create_app` on a free port. The env: `AGENT_API_KEY`, `MODEL_API_KEY` (a preview token issued with `max_tool_calls` = the plan's limit and `long_running=True`), `MODEL_BASE_URL` = relay `/gateway`, `ZEROLAG_TOOLS_URL` = relay.
  - Wait for `/health` (60 s).
  - For each case: `POST /v1/tasks` with the case's input and limits. Then follow `GET /v1/tasks/{id}/events`, counting events.
    - **Kill cases:** at `kill_after_events`, send SIGKILL, restart the same package and data dir, wait for `/health`, then poll until the task is terminal.
    - **Cancel cases:** `POST /cancel` at `cancel_after_events`.
  - Evaluate with `evaluate_task`. A failure is re-run once, as quick builds do.
  - **Resume check:** for kill cases, also fail with `"The agent redid finished work after a restart."` if any tool step key in the tool trace ran more than twice. Use the agent's `/v1/tasks/{id}` tool trace or the gateway's tool events grouped by run ID.
  - The case timeout is 10 min.
  - **No restart:** if the agent doesn't answer `/health` within 60 s after a restart, the case fails with `"The agent didn't come back after a restart."` (Review Focus 2).
  - **Daily cap:** a 429 cap refusal during a case raises `CapReached` with the existing sentence (Review Focus 5).
  - **Cleanup:** always kill the subprocess and remove the temp dir. The token is revoked through the existing shielded revoke.

- [ ] **Step 1: Write the failing tests.** Use a real rendered `task` package and the in-process fake model the service tests already use for builds (see `tests/test_generate_runner.py` / `test_runtime_tool_agents.py` for how model calls are faked through the gateway).
  - `test_task_case_succeeds`
  - `test_kill_case_resumes_and_passes`
  - `test_kill_case_without_restart_fails_plainly`: the restart is patched to never come up, and the exact sentence is returned within 90 s.
  - `test_cancel_case`
  - `test_cap_reached_mid_case`
  - `test_build_uses_task_runner_for_task_plans`: `build.py` dispatch, timeouts 30 min and 10 min.
  - `test_relay_streams_and_stops`
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the service suite and the template suite. Expected: PASS. No processes are left behind; assert this in a fixture.
- [ ] **Step 5: Commit** with `feat(generate): build tests for long-running agents, with a restart`.

### Task 8: Preview (Test tab) for `task` agents

**Files:**
- Modify: `runtime/target.py` (allow a preview volume `zl-data-preview-<slug-or-project>`; `_volumes` currently refuses preview volumes), `runtime/inprocess.py` (data dir per project), `runtime/preview.py` (task routes, clamp, token flags), `runtime/agents.py` (env adds `WEBHOOK_SECRET` when given)
- Test: `tests/test_runtime_preview.py`, `tests/test_runtime_target.py`, `tests/test_runtime_inprocess.py`

**Interfaces:**
- Produces Studio-facing routes (plan 3 consumes them). Each is behind the existing owner auth and forwarded to the session's agent:
  - `POST /api/projects/{id}/preview/tasks`: the body is forwarded after clamping `limits.time_minutes` to ≤ 15, inserting it when missing.
  - `GET /api/projects/{id}/preview/tasks`
  - `GET /api/projects/{id}/preview/tasks/{task_id}`
  - `GET /api/projects/{id}/preview/tasks/{task_id}/items`
  - `POST /api/projects/{id}/preview/tasks/{task_id}/cancel`
  - `GET /api/projects/{id}/preview/tasks/{task_id}/events` (SSE, streamed, honours `Last-Event-ID`)
  - `POST /api/projects/{id}/preview/restart`: `task` previews only. It restarts the agent with the same volume ("Simulate a restart", spec §6.12).
- **Tokens:** a `task` preview's token is issued with `max_tool_calls` = the plan's limit and `long_running=True`.

- [ ] **Step 1: Write the failing tests.**
  - The time clamp: 30 → 15, missing → 15, 5 stays 5.
  - The routes forward, and the SSE route streams events and passes `Last-Event-ID`.
  - A preview volume is attached only for `task` plans.
  - Restart keeps the data, so a task created before the restart is still listed after it.
  - A `chat` preview gets 404 with a sentence on the task routes.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the service suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(runtime): test sessions for long-running agents`.

### Task 9: Deploy, the public proxy and Activity for tasks

**Files:**
- Modify: `runtime/deploy.py` (`WEBHOOK_SECRET` generate, reuse and rotate; token flags; stop timeout), `runtime/target.py` (`STOP_TIMEOUT_S` per role and template: 30 s for `task`), `runtime/proxy.py` (streams), `runtime/activity.py` (tasks)
- Test: `tests/test_runtime_deploy.py`, `tests/test_agent_proxy.py`, `tests/test_runtime_activity.py`

**Interfaces:**
- **Deploy:**
  - A `task` agent's first deploy generates `WEBHOOK_SECRET` and returns it once in the deploy response as `webhookSecret`, the same way the agent key is shown.
  - A redeploy reuses the old container's `WEBHOOK_SECRET`, `AGENT_API_KEY` and volume (Review Focus 4).
  - `POST /api/projects/{id}/deployment/webhook-secret` rotates the secret and returns it once.
  - The deployed token gets `max_tool_calls` and `long_running`.
- **Public proxy:**
  - Requests whose upstream response is `text/event-stream` don't count toward `MAX_IN_FLIGHT` after the headers arrive. They use a separate budget `MAX_STREAMS = 50` per agent (429 `BUSY_MESSAGE` past it), and have no total timeout: the read timeout is 60 s, which keep-alives every 15 s satisfy.
  - `MAX_BODY` for `POST …/v1/tasks` is `2 MB + 64 KB`; other paths keep 1 MB.
- **Activity:**
  - `GET /api/projects/{id}/tasks?cursor=&status=` lists tasks from the deployed agent, or else the test session (as runs do today), cleaned and capped like runs.
  - `GET /api/projects/{id}/tasks/{task_id}` returns the task with its events (up to 500) and its first 100 items.

- [ ] **Step 1: Write the failing tests.**
  - The secret is generated once, reused on redeploy, rotated, and never logged or put in errors. The stop timeout is 30 s for `task` containers.
  - An SSE response through the proxy stays open past 150 s with keep-alives (use a short injected timeout in the test), does not take a `MAX_IN_FLIGHT` slot, and the 51st stream gets 429.
  - A 1.5 MB task body passes, and a 1.5 MB `/v1/runs` body gets 413.
  - Activity lists tasks for a deployed `task` agent and for a test session, with cleaning and caps.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the service suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(runtime): deploy, proxy and activity for long-running agents`.

### Task 10: Rebuild on the latest template

**Files:**
- Modify: `generate/build.py` (a rebuild that re-renders stored slots with no builder model), `generate/routes.py`, the project/build summary (`summary()` gains `templateVersion` and `latestTemplateVersion`)
- Test: `tests/test_generate_build.py`, `tests/test_projects_api.py`

**Interfaces:**
- `POST /api/projects/{id}/rebuild-template` starts a build from the latest plan version and the latest build's stored `prompt.md` and `tests/cases.yaml`. It re-renders on the current template (Task 3's `render`), then runs checks and test cases. It makes **no** builder model call.
- `409` with `"This agent is already on the latest template."` when the version is unchanged. When the major version differs, the response carries `warning: "Tasks still running will be stopped."`.

- [ ] **Step 1: Write the failing tests.**
  - With stamp `chat@1` (the old form), the rebuild is offered and the stamp becomes `chat@1.0`. This is the minor path.
  - No builder model call is made (the fake builder is asserted unused).
  - 409 on the same version.
  - A fake template major bump returns the warning.
- [ ] **Step 2: Run them** and check they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the service suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(generate): rebuild an agent on the latest template`.

### Task 11: Live test and docs

**Files:**
- Modify: `services/zerolag/tests/test_live.py` (opt-in), `README.md`, `.env.example`
- Test: `tests/test_live.py::test_live_build_task_agents`

- [ ] **Step 1: Write the live test**, gated on `ZEROLAG_LIVE=1`, under $2.
  - Build a research `task` agent and a batch agent through the real builder, then run a task on each through the test session.
  - Kill each mid-task through `/preview/restart` and check it resumes.
  - Check that Activity lists the tasks and that Usage shows their spend.
- [ ] **Step 2: Write the README** sections, in the README's plain style:
  - long-running agents: what they do, the limits, the tasks API through the public URL, live progress, cancel, webhooks with the secret shown once and rotation, the Test tab restart;
  - the $20 cap.
- [ ] **Step 3: Run** `scripts/check`. Expected: `check passed`. The live test (up to $2 of model spend) runs only if the user approves the spend; otherwise skip it and say so in the report.
- [ ] **Step 4: Commit** with `docs: long-running agents in Zerolag; live test`.
