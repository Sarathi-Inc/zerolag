# Agents inside Zerolag, plan 1: native chat and io agents, no download — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Chat and io agents run inside the Zerolag API with their data in Zerolag's Postgres (deploy, Try and build checks), the package download is gone, and every existing integration keeps working unchanged.

**Architecture:** The chat/io skeleton app (`templates/{chat,io}/skeleton/app/`) is ported into a new package `services/zerolag/zerolag/agents/` as a per-agent FastAPI app whose store is Zerolag's Postgres, scoped by `(project_id, env, session)`. A native router (an ASGI app, never mounted publicly) serves every native agent at an internal address `native/<project_id>/<env>/<session>`; that string is what `AgentRuntime.deployed_container` and `PreviewSession.container` hold. A thin target wrapper and the two HTTP helpers (`agents.call_agent`, `agents.get_agent`) plus the public proxy send native names to the router in-process, so every reader (activity, feedback sync, autonomy, hand-offs, evals) keeps its current code. Task agents stay in containers until plan 2.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async + Alembic (Postgres), httpx/httpx2 `ASGITransport`, anthropic SDK, pytest (+xdist), Next.js Studio.

**Spec:** `docs/superpowers/specs/2026-12-22-agents-inside-zerolag-design.md`

## Global Constraints

- Work in `.worktrees/agents-inside-zerolag` (branch `docs/agents-inside-zerolag`); merge `main` in regularly. Migrations start at `0073` (main's head is `0072`); if main moves past it, renumber and fix the head assertion in `services/zerolag/tests/test_migrations.py`. (Renumbered to `0076` when Level 10 plan 2c merged: 0073–0075 are main's; then to `0078` when Level 10 plan 3 merged: 0076–0077 are main's.)
- Public surface unchanged: paths, methods, status codes, JSON shapes, headers (`X-User-Id`, `X-Deleted`) and `zla_`/`zlp_` auth at `/agents/<slug>/…` exactly as the skeleton serves them today. Any difference a caller can see is a bug.
- Models only through Zerolag's gateway, metered against the owner's cap; tools only through the tool gateway with the agent's `agent` token (`MODEL_BASE_URL`/`ZEROLAG_TOOLS_URL` become in-process `ASGITransport`s to the Zerolag app).
- Tool results are untrusted data in every prompt (keep the skeleton's system suffix and `neutralise` verbatim).
- Agents require `ZEROLAG_SECRET_KEY`: without it a chat/io deploy and a Try session are refused with exactly `Agents need ZEROLAG_SECRET_KEY set.`; nothing is ever stored unsealed in its place.
- Errors shown to people are plain sentences; never keys, URLs or headers.
- A request's writes are committed before its response (`tests/test_commit_before_response.py` must keep passing and cover the new routes).
- `RUNTIME_VERSION = "agents-1"` (in `zerolag/agents/version.py`), recorded on every run and every stored case run.
- Load ceilings (settings, env-overridable): `agent_runs_per_owner_max = 10`, `agent_runs_max = 50` concurrent model-running requests (runs, messages, MCP calls, A2A sends); over a ceiling, REST and MCP get 429 with `Too many agent runs are going at once. Try again in a moment.`, and A2A gets a JSON-RPC error with the same sentence
- Keep Level 10 plan 2b's rules: a co-editor gets 404 on the owner's real runs (`runtime/activity.py` `_owned`), a co-editor's Try replies are treated as a collaborator's (`runtime/preview.py` `_owned`), feedback reaches the owner without the rater's data, personal tokens reach shared agents at the person's level.
- Conventional Commits, each ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Commit only inside this plan's tasks.

## Review Focus

1. **A legacy container agent whose container is gone** (volume left, container removed) is redeployed: its history must not be silently dropped. Expected: the deploy fails with `This agent's history couldn't be moved yet. Try again later.` and the agent stays as it was (Task 7 test).
2. **Preview and check rows leaking into the deployed view**: a run made in Try or in a build check must never appear in the deployed agent's `GET /v1/runs` (even `allUsers=true`), and vice versa (Task 3 test).
3. **The secret key changed after deploy** (sealed token or key can't be opened): the agent answers 409 `Redeploy this agent to use it.` and activity shows the empty/error state, never a 500 (Task 6 test).
4. **A redeploy while requests are in flight**: requests that started on the old build finish on it; new requests use the new build; no request sees a half-built config (Task 6 test: router cache keyed by build id).
5. **Deleting an agent's project**: its rows go (FK cascade) and its slug answers 404 at once (Task 1 and Task 6 tests).

---

### Task 1: Tables and columns (migration 0073)

**Files:**
- Create: `services/zerolag/zerolag/agents/__init__.py` (empty), `services/zerolag/zerolag/agents/models.py`, `services/zerolag/migrations/versions/0073_native_agents.py`
- Modify: `services/zerolag/zerolag/runtime/models.py` (AgentRuntime), `services/zerolag/zerolag/versions/models.py` (CaseRun), the module that imports all models for Alembic/metadata (follow how `orgs/models.py` is registered)
- Test: `services/zerolag/tests/agents/test_models.py`, `services/zerolag/tests/test_migrations.py` (head → `0073`)

**Interfaces:**
- Produces (`zerolag/agents/models.py`), every table with scope columns `project_id` (FK `projects.id` ON DELETE CASCADE, indexed), `env` (CHECK in `deployed|preview|check`), `session` (str, `""` for deployed):
  - `NativeRun` `native_runs`: `seq` BigInteger PK autoincrement; `id` str; `created_at`; `status` (`succeeded|failed`); `input_json` Text; `output` Text|None; `model` str|None; `input_tokens`, `output_tokens`, `latency_ms` int|None; `error` Text|None; `conversation_id` str|None; `user_id` str|None; `tool_calls_json` Text|None; `build_id` str|None; `runtime_version` str. Unique `(project_id, env, session, id)`; index `(project_id, env, session, user_id)`.
  - `NativeConversation` `native_conversations`: PK `(project_id, env, session, id)`; `created_at`; `user_id`.
  - `NativeMemory` `native_memories`: PK `(project_id, env, session, id)`; `user_id`, `text` (≤200), `status` (`active|closed`), `created_at`, `updated_at`, `closed_at`, `replaces_id` — the skeleton's `memories` columns (`templates/chat/skeleton/app/memory.py:89`).
  - `NativeFeedback` `native_feedback`: PK `(project_id, env, session, id)`; the skeleton's `feedback` columns (`templates/chat/skeleton/app/feedback.py:65`), unique `(project_id, env, session, run_id, user_key)`.
  - `ENVS = ("deployed", "preview", "check")`.
- `AgentRuntime.agent_token_sealed: Mapped[str | None]` (Text, default None).
- `CaseRun.runtime_version: Mapped[str | None]` (String, default None).
- The migration also deletes `build_files` rows whose path starts with `.standalone/` (the download's leftovers; check the table/column names in `generate/models.py`). Downgrade drops the tables and columns (deleted rows are not restored; say so in the docstring).

- [ ] **Step 1: Write the failing tests**: `test_agent_tables_round_trip` (insert one row per table, read back), `test_scope_unique` (same `(project_id, env, session, id)` twice raises IntegrityError; same id in another env is fine), `test_rows_go_with_the_project` (delete the project → zero rows in all four tables), `test_standalone_build_files_removed` (migration test: a `.standalone/x` row is gone after upgrade, a normal row stays); update the head assertion to `0073`.
- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/agents/test_models.py tests/test_migrations.py -v` — expect FAIL (no module / head is 0072).
- [ ] **Step 3: Implement** the models, columns and migration `0073` (revision `"0073"`, down_revision `"0072"`, style of `0072_editor_releases.py`).
- [ ] **Step 4: Run** the same command — expect PASS.
- [ ] **Step 5: Commit** `feat(agents): tables for native agents' runs, conversations, memory and feedback`

### Task 2: Agent config and runtime version

**Files:**
- Create: `services/zerolag/zerolag/agents/config.py`, `services/zerolag/zerolag/agents/version.py`
- Test: `services/zerolag/tests/agents/test_config.py`

**Interfaces:**
- `version.py`: `RUNTIME_VERSION: str = "agents-1"`.
- `config.py`:
  - `@dataclass(frozen=True) class AgentConfig`: `template: Literal["chat","io"]`, `name`, `model`, `prompt` (the build's `prompt.md`, learned rules included), `tool_specs: tuple[dict, ...]` (agent.yaml `tools`, verbatim), `output_format: Literal["text","json"]`, `output_schema: dict | None`, `memory: dict | None` (`memory.json`: `remember`, `retentionDays`), `skills: Mapping[str, str]` (every `skills/**` file path → text), `plan_version: int | None`, plus whatever else the skeleton's `settings.py`/`runs.py` read from `agent.yaml` (keep the same field names).
  - `def from_files(files: Mapping[str, str]) -> AgentConfig` — parses `agent.yaml` (yaml.safe_load), `prompt.md`, `memory.json` the way the skeleton's `settings.py` does; raises `ValueError("…plain sentence…")` for a task template or a package it can't read.
  - `async def for_build(app, build_id: str) -> AgentConfig` — `images.package_files(db, build_id)` then `from_files`, cached in `app.state.agent_configs: dict[str, AgentConfig]` (bounded: keep the newest 256).
  - `def is_native_template(template: str) -> bool` → `template in ("chat", "io")`.

- [ ] **Step 1: Write failing tests**: `test_from_rendered_chat` and `test_from_rendered_io_json` (render with `generate.templates.render` from a small PRD as `generate` does; assert prompt, tools, output schema, memory, skills parsed), `test_task_package_refused` (ValueError), `test_for_build_is_cached` (second call doesn't query; different build id → different config).
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_config.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): read an agent's version into one config`

### Task 3: Scoped store (runs, conversations, users)

**Files:**
- Create: `services/zerolag/zerolag/agents/scope.py`, `services/zerolag/zerolag/agents/store.py`
- Test: `services/zerolag/tests/agents/test_store.py`

**Interfaces:**
- `scope.py`: `@dataclass(frozen=True) class AgentScope: project_id: str; env: Literal["deployed","preview","check"]; session: str = ""`; `def name(self) -> str` → `"native/<project_id>/<env>/<session>"`; `def parse(name: str) -> AgentScope | None`; `def is_native(name: str | None) -> bool`.
- `store.py`: a class `Store(sessionmaker, scope: AgentScope, build_id: str | None)` with the same method names and return shapes as the skeleton's `store.py` and the persistence parts of `runs.py` (insert run, get run, list runs with `limit≤100`, `cursor=seq`, `allUsers`, conversations create/get/history of the 40 earlier successful turns, delete a user returning the deleted count), every query filtered by the scope, every insert stamping `build_id` and `RUNTIME_VERSION`. No `create_all`/`_add_missing_columns` (Alembic owns the schema). Keep the JSON log line per run (`store.py:235` in the skeleton).
- `async def delete_scope(sessionmaker, scope: AgentScope) -> None` — removes every row of a preview/check scope (refuses `env="deployed"`).

- [ ] **Step 1: Write failing tests**: `test_runs_paged_by_seq`, `test_users_kept_apart` (the skeleton's "no user is its own user" rule), `test_all_users_lists_everyone`, `test_preview_rows_never_in_deployed` (Review Focus 2: runs in `preview`/`check` scopes are absent from the deployed scope's list and get, `allUsers` included), `test_delete_user_counts`, `test_delete_scope_refuses_deployed`, `test_run_records_build_and_runtime_version`.
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_store.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): a store scoped to one agent's deployed, Try or check data`

### Task 4: The agent app — REST, model, tools and skills

**Files:**
- Create: `services/zerolag/zerolag/agents/app.py`, `agents/model.py`, `agents/tools.py`, `agents/runs.py`, `agents/auth.py`, `agents/caller.py`, `agents/skills.py`, `agents/output.py`
- Create tests: `services/zerolag/tests/agents/conftest.py`, `tests/agents/fakes.py`, ported `tests/agents/test_rest.py`, `test_tools_loop.py`, `test_skills.py`, `test_hardening.py`, `test_users.py` (each parametrised over `chat` and `io` where the skeleton tests exist for both)

**Interfaces:**
- `def create_agent_app(config: AgentConfig, scope: AgentScope, *, sessionmaker, model_http, tools_http, model_token: str, agent_key_check: Callable[[str], bool], build_id: str | None, public_url: str | None = None) -> FastAPI` — the skeleton's `create_app` for chat/io with:
  - `model.py`, `auth.py`, `caller.py`, `runs.py`, `api.py` ported verbatim in behaviour (limits `MAX_TOOL_CALLS=10`, `RUN_DEADLINE_S=120`, `FINAL_TURN_S=20`, `MAX_RESULT_CHARS=20000`, `GATEWAY_TIMEOUT_S=25`, `MAX_TOKENS=4096`, 40 earlier turns, cost from `x-zerolag-cost-usd`, retry rules) — `auth.py` checks the bearer with `agent_key_check` instead of comparing to an env value.
  - `tools.py`: gateway mode only (delete the standalone branch, `_local`, `_run_here`, `standalone_context`); `POST {tools}/tools/{name}` with the model token and `X-Zerolag-Run-Id`; `use_skill`/`skill_file` answered locally.
  - `skills.py`: the skeleton's skills behaviour over `config.skills` (a mapping, not a directory): adapt `zerolag/tools/skills_local.py` functions to take `Mapping[str, str]`; keep `MAX_SKILL_CALLS=20`.
  - `output.py`: io's JSON output rules (`templates/io/skeleton/app/runs.py:93` and `schema.py`); reuse `generate/schema.py` if its checker is the one the skeleton copies, else port `schema.py`'s `check(value, schema) -> str | None`.
  - No lifespan work beyond what runs need; nothing touches the filesystem.
- `tests/agents/fakes.py`: move `FakeModel`, `FakeGateway`, `tool_use`, `wants`, `a2a_message` from `templates/conftest.py` (copy now; the template copies go in plan 3).
- `tests/agents/conftest.py`: fixture `make_native_agent(template, replies=None, prd=None, tools=None, gateway=None, skills=None, memory=None)` → async context yielding an object with `client` (httpx2 over `ASGITransport(app)`, base `http://agent.test`), `model`, `gateway`, `scope` — same shape as `templates/conftest.py:make_agent`'s `Agent` so ported tests change only their fixture name. It renders the package with `generate.templates.render`, builds `AgentConfig.from_files`, a fresh `check` scope, and `create_agent_app` with `MockTransport(fake.handler)` clients.

- [ ] **Step 1: Port the tests**: copy `templates/chat/tests/{test_rest,test_tools_loop,test_skills,test_hardening,test_users}.py` and their io counterparts into `tests/agents/`, switch them to `make_native_agent`, drop assertions about files on disk, `.env.example`, README and standalone mode. Add `test_runs_are_in_postgres` (a run is a row in `native_runs` with the scope, build id and `agents-1`).
- [ ] **Step 2: Run** `uv run pytest tests/agents -v` — FAIL (no app).
- [ ] **Step 3: Implement** the modules above.
- [ ] **Step 4: Run** `uv run pytest tests/agents -v` — PASS.
- [ ] **Step 5: Commit** `feat(agents): chat and io agents served by Zerolag`

### Task 5: Memory, feedback, MCP and A2A

**Files:**
- Create: `services/zerolag/zerolag/agents/memory.py`, `agents/feedback.py`, `agents/mcp_server.py`, `agents/a2a.py`
- Modify: `agents/app.py` (mount them)
- Test: ported `tests/agents/test_memory.py`, `test_feedback.py`, `test_mcp_a2a.py`

**Interfaces:**
- Ported from the chat/io skeleton with the same routes, limits and rules: per-user memory (`/v1/users/{uid}/memory` GET/POST/DELETE, 409 when memory is off, 40 facts in the prompt, `remember`/`forget` tools, dedupe, per-user lock, 24 h sweep, 90-day keep of closed facts); memory checks import Zerolag's own module (the one `templates/chat/skeleton/app/memory_checks.py`'s header says it copies), not a copy; feedback (`/v1/runs/{id}/feedback`, `/v1/feedback`, `PUT /v1/feedback/{id}/status`, nine statuses) on `native_feedback`; MCP at `/mcp` (stateless, JSON; chat `send_message`, io `run`); A2A card (public, `PUBLIC_URL` = `public_url` argument) and JSON-RPC `/a2a` (v1.0 and v0.3), contextId → conversation.
- Fix while porting: memory's free tools are the registry names `("calculator", "datetime_now")`, not `("clock", "calc")`.

- [ ] **Step 1: Port the tests** (`templates/chat/tests/test_memory.py`, `test_feedback.py`, `test_mcp_a2a.py` and io's) to `make_native_agent`; add `test_remember_allowed_after_calculator` (a `calculator` call then `remember` saves the fact) and `test_remember_refused_after_web_search` (unchanged guard).
- [ ] **Step 2: Run** `uv run pytest tests/agents -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat(agents): memory, feedback, MCP and A2A for native agents`

### Task 6: The native router, the target wrapper and the ceilings

**Files:**
- Create: `services/zerolag/zerolag/agents/router.py`, `agents/target.py`
- Modify: `services/zerolag/zerolag/app.py` (wrap the target; `app.state.native_http`; `_start_jobs`'s `InProcessTarget` check looks through the wrapper), `runtime/agents.py` (`call_agent`, `get_agent`), `runtime/proxy.py` (`agent_proxy`: native names go to `native_http`), `config.py` (two ceilings)
- Test: `services/zerolag/tests/agents/test_router.py`, `tests/agents/test_load.py`

**Interfaces:**
- `router.py`:
  - `def build_router(app) -> ASGIApp` — dispatches `/{project_id}/{env}/{session?}/{path}` (the scope name) to a cached `create_agent_app`; cache `app.state.native_apps` keyed by `(scope.name(), build_id)` so a redeploy never changes an app mid-request (Review Focus 4).
  - Resolution: `deployed` → `AgentRuntime` by project with `deployed_status == "running"` and `deployed_container == scope.name()`; key check `hash_token(given) == agent_key_hash`; model token `unseal(agent_token_sealed)`; build `deployed_build_id`; `public_url = settings.agent_public_url(slug)`. `preview` → the session in `app.state.previews` (keyed `(project_id, person_id)` since Level 10 plan 2c) of that project whose `container == scope.name()`; key `app.state.preview_keys[(project_id, person_id)]`; ceiling counted against `session.person_id`; token `session.model_token`; build `session.build_id`. `check` → `app.state.native_checks[scope.name()]` (registered by Task 9).
  - Unknown/stopped → 404 `{"detail": "This agent isn't deployed."}` (the proxy's `NOT_DEPLOYED_MESSAGE`). A sealed value that won't open → 409 `Redeploy this agent to use it.` (Review Focus 3).
  - Ceilings on `POST` to `/v1/runs`, `/v1/conversations/{id}/messages`, `/mcp`, `/a2a`: per owner `settings.agent_runs_per_owner_max` (10), all `settings.agent_runs_max` (50); 429 with the constraint's sentence. Check scopes are exempt.
  - Model and tool clients: `httpx2.AsyncClient(transport=ASGITransport(app))` at the gateway's in-process base URL (as `generate/runner.py` does), one per process, closed on shutdown.
- `target.py`: `class NativeAwareTarget` wrapping a `DeployTarget`: for `is_native(name)` — `status` → `"running"` when the router can resolve it, else `"missing"` (use the `Status` values `target.py` defines); `url` → `http://native.zerolag.internal/<name>`; `env` → `{"AGENT_API_KEY": …, "MODEL_API_KEY": …}` from the sealed values (deployed) or the session (preview), so `activity.deployed_source` and deploy's key reuse work unchanged; `stop`/`remove`/`remove_volume`/`remove_image` no-ops; everything else delegates. Attribute `inner`.
- `app.state.native_http`: `httpx.AsyncClient(transport=httpx.ASGITransport(build_router(app)), base_url="http://native.zerolag.internal", cookies=no_cookies(), trust_env=False)`.
- `agents.call_agent`/`get_agent` and `proxy.agent_proxy` use `app.state.native_http` when `is_native(name)`; the proxy keeps every check, cap and header rule it applies today.

- [ ] **Step 1: Write failing tests**: `test_proxy_reaches_native_agent` (a native deployed agent answers `POST /agents/<slug>/v1/runs` with its `zla_` key; wrong key 401 as today), `test_use_token_reaches_native_agent` (a `zlp_` use token is swapped for the key, audit row written — 2b rule), `test_unknown_scope_404`, `test_stopped_agent_404`, `test_deleted_project_404` (Review Focus 5), `test_unreadable_seal_409`, `test_redeploy_mid_request` (a request held open on build A finishes on A while a new one uses B), `test_activity_reads_native_runs` (Studio runs list for a native agent through `activity.list_runs`), `test_owner_ceiling_429` and `test_global_ceiling_429`; `test_load.py::test_api_stays_responsive_at_ceiling` (fake model blocked on an event, 50 runs in flight: `GET /api/health` answers within 1 s, the 51st run gets 429).
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_router.py tests/agents/test_load.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS; also `uv run pytest tests/test_runtime_proxy*.py tests/test_activity*.py -v` (whatever the proxy/activity test files are named) — PASS.
- [ ] **Step 5: Commit** `feat(agents): one in-process router serves every native agent`

### Task 7: Deploy chat and io natively; move existing container agents on redeploy

**Files:**
- Create: `services/zerolag/zerolag/agents/legacy.py`
- Modify: `runtime/deploy.py` (`_prepare`, `_finish`, `_failed`, `startup`), `runtime/target.py` (`DeployTarget.read_file`, `LocalDocker`, `FakeTarget`)
- Test: `services/zerolag/tests/agents/test_deploy.py`, `tests/agents/test_legacy.py`; update `tests/test_runtime_deploy.py` cases that assumed a chat/io container

**Interfaces:**
- `DeployTarget.read_file(name: str, path: str) -> bytes | None` — `LocalDocker` via the container's `get_archive` (works for stopped containers; extract the single file from the tar; cap 512 MB); `FakeTarget` from a `files: dict[str, dict[str, bytes]]` it holds; `None` when the container doesn't exist.
- `legacy.py`:
  - `@dataclass class CopyReport: runs: int; conversations: int; memories: int; feedback: int`
  - `async def copy_from_container(app, project_id: str, container: str) -> CopyReport` — reads `/agent/data/runs.db` with `read_file`, opens it with `sqlite3` in a temp dir, copies `runs`, `conversations`, `memories`, `feedback` into the deployed scope keeping their ids and timestamps (`runtime_version` `"container"`, `build_id` the container's deployed build), skips rows already present (idempotent). Raises `LegacyUnreadable` when the file or container is missing (Review Focus 1).
- Deploy for a chat/io build (`config.is_native_template`):
  - Refuse without the secret key: 503 `Agents need ZEROLAG_SECRET_KEY set.` (before any state change).
  - No image, container or health wait: reuse or issue the `agent` token exactly as `_finish` does today (reading the old plaintext through `target.env`), seal it into `agent_token_sealed`, seal the key as today, set `deployed_container = AgentScope(project_id, "deployed").name()`, `deployed_build_id`, `deployed_status="running"`, `deployed_at`; record the deploy as today (`_record_live`).
  - If the previous `deployed_container` is a Docker name: `copy_from_container` first; on `LegacyUnreadable` the deploy fails with `This agent's history couldn't be moved yet. Try again later.` and the old container keeps serving. On success remove the old container (keep its volume until plan 3).
  - Task builds keep today's container path untouched.
  - `startup()` reconcile: native records are never marked failed for having no container.

- [ ] **Step 1: Write failing tests**: `test_native_deploy_is_instant` (status `running` with no `target.run` call), `test_deploy_refused_without_secret_key`, `test_redeploy_keeps_key_and_token` (same `zla_` key works; token reused when tools unchanged), `test_release_and_revert_redeploy_natively` (through `deploy._start_deploy`), `test_legacy_agent_moves_on_redeploy` (FakeTarget container with a runs.db holding runs, a conversation, two users' memories, feedback → all visible through the native API afterwards, old container removed, volume kept), `test_legacy_copy_idempotent`, `test_legacy_missing_container_fails_safely` (Review Focus 1), `test_task_deploy_still_uses_a_container`.
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_deploy.py tests/agents/test_legacy.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** those plus `uv run pytest tests/test_runtime_deploy.py tests/test_versions.py -v` — PASS (update chat/io expectations there to native).
- [ ] **Step 5: Commit** `feat(deploy): chat and io agents deploy in seconds, inside Zerolag`

### Task 8: Try sessions for chat and io

**Files:**
- Modify: `runtime/preview.py` (`_start_locked`, `_stop_locked`, `restart_preview`, `startup`)
- Test: `services/zerolag/tests/agents/test_preview.py`; update `tests/test_runtime_preview*.py` chat/io cases

**Interfaces:**
- For a chat/io build: refuse without the secret key (same sentence as Task 7); no image or container; issue the preview token exactly as today; `container = AgentScope(project_id, "preview", session=token.id).name()`; store `PreviewSession` and `preview_keys` as today; record the session as today (a `preview_sessions` row since Level 10 plan 2c, which replaced `AgentRuntime.preview_*`).
- `_stop_locked` for a native session: `store.delete_scope(...)` for its scope, then today's token revoke.
- `restart_preview` for chat/io: returns the live session (nothing to restart).
- Task builds keep today's container path.

- [ ] **Step 1: Write failing tests**: `test_try_chat_native` (start, message, conversation, memory clear via the Studio routes), `test_try_rows_deleted_on_end`, `test_try_refused_without_secret_key`, and the 2b acceptance tests: `test_coeditor_try_is_collaborator_view` (a co-editor's Try replies hide the owner's spending refusals), `test_coeditor_404_on_owner_runs` (a co-editor gets 404 from the activity runs list of a native deployed agent), `test_coeditor_try_pays_with_own_token` (session token's owner is the co-editor).
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_preview.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it plus the preview and activity test files — PASS.
- [ ] **Step 5: Commit** `feat(preview): chat and io Try sessions run inside Zerolag`

### Task 9: Build checks, saved tests and the release check

**Files:**
- Modify: `generate/runner.py` (`run_cases` / `_build` for chat/io), `versions/runs.py` (`store_run` records `runtime_version`; `run_saved` unchanged in signature)
- Create: `services/zerolag/zerolag/agents/release_check.py`
- Modify docs: `CLAUDE.md` ("Check before merging": run the release check when `RUNTIME_VERSION` changes)
- Test: `services/zerolag/tests/agents/test_checks.py`, `tests/agents/test_release_check.py`

**Interfaces:**
- `run_cases` for a chat/io package: instead of importing the package, build `create_agent_app(AgentConfig.from_files(files), AgentScope(project_id or "none", "check", uuid), …)` with the run's existing in-process gateway client for model and tools, register it in `app.state.native_checks` for the run, and serve it through `_serve` exactly as today; `delete_scope` and unregister in the `finally`. Task packages keep the current path. Signature of `run_cases` unchanged.
- `store_run(...)` and the improver/autonomy paths that write `CaseRun` set `runtime_version=RUNTIME_VERSION` for chat/io builds.
- `release_check.py`: `async def check(app, *, accept: bool = False) -> ReleaseReport`; `def main(argv: list[str] | None = None) -> int` for `python -m zerolag.agents.release_check [--yes] [--accept]`:
  - For every deployed native agent with saved cases: before running, print the number of agents and cases and that each case is metered like a test run; ask to continue unless `--yes`.
  - Run `versions.runs.run_saved(app, project_id, owner_id, deployed_build_id)`; compare with the latest stored `CaseRun` of the same `version_number` whose `runtime_version` differs (case id → passed); a case that passed before and fails now is a regression.
  - Store the new results with `store_run` (now carrying `RUNTIME_VERSION`).
  - Report per agent and case; exit 1 when any regression exists unless `--accept` (then record the acceptance in the report text and exit 0).
  - `@dataclass class ReleaseReport: agents: int; cases: int; regressions: list[tuple[str, str, str]]` (project id, case id, agent name).

- [ ] **Step 1: Write failing tests**: `test_build_check_runs_native` (a chat build's cases pass through the native app; no module import), `test_check_rows_removed`, `test_case_run_records_runtime_version`, `test_release_check_finds_regression` (stored run on `agents-0` passed case X; new run fails X → exit 1, named in the report), `test_release_check_accept`, `test_release_check_asks_before_spending` (no `--yes` and answer "n" → nothing runs).
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_checks.py tests/agents/test_release_check.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them plus `uv run pytest tests/test_generate*.py tests/test_versions.py tests/test_improve*.py -v` — PASS.
- [ ] **Step 5: Commit** `feat(agents): build checks on the native runtime and a release check for runtime changes`

### Task 10: Remove the package download

**Files:**
- Modify: `runtime/deploy.py` (delete `package_zip`, `_shippable`, `_add`, `NO_PACKAGE_MESSAGE`, `LARGE_HEADER`, `LARGE_SNAPSHOT`, `REBUILD_MESSAGE`, now-dead imports), `runtime/images.py` (`STANDALONE_PREFIX`, `standalone_variants`; `package_files` keeps working without the prefix filter), `generate/build.py` (`STANDALONE_PREFIX`, the variants block ~627-640), `generate/templates.py` (`uses_knowledge`, the `standalone=` parameters, `STANDALONE_PATHS`, `standalone_files`)
- Delete: `services/zerolag/zerolag/knowledge/snapshot.py`, `templates/test_knowledge_snapshot.py`, `templates/fixtures/pre_knowledge/`, the snapshot test file under `services/zerolag/tests/` (`test_knowledge_snapshot.py`)
- Modify tests: `tests/test_runtime_deploy.py` (drop the three `test_package_zip*` and the `package.zip` row in `test_another_user_gets_404`), `tests/test_versions.py` (`test_package_download_uses_the_current_version`), `tests/test_route_sweep.py:781`, `tests/test_sharing_routes_open.py:454`, `tests/test_skills_render.py` (`test_standalone_files_keep_skills`)
- Studio: `apps/studio/components/studio/project-deploy.tsx` (`DownloadButton` and its two uses, `Download` import), `apps/studio/lib/data/deploy.ts` (`packageUrl`), `apps/studio/e2e/deploy-tab.spec.ts:141-146`, `e2e/knowledge-agent.spec.ts:4` comment
- Copy: `apps/studio/app/(studio)/agents/page.tsx:179`, `lib/new-agent.ts:22`, `app/docs/page.tsx:13-14`, landing `ownership.tsx:91-94`, `promises.tsx:28,31` (keep the self-hosting-Zerolag sentence), `questions.tsx:22`
- Docs: `README.md:27-29`, `docs/guide.md` (:51-52, :478, the "generated package" section :1209-1246, :602), `CLAUDE.md` (intro lines 3-4: agents run inside Zerolag; the Docker hard rule: only task agents still run as containers, until plan 3), `docs/agent-builder-capability-levels.md` (Level 10: "Remove the package download" done; the "Needed at every level" line)
- Test: `services/zerolag/tests/agents/test_no_download.py`

**Interfaces:** none new. Replacement copy: "Runs inside Zerolag, as an API, an MCP server and an A2A agent." for the agent-list note and new-agent text; landing lines say agents run on hosted Zerolag or your own copy of Zerolag (the levels doc's wording).

- [ ] **Step 1: Write failing test** `test_package_zip_is_gone` (`GET /api/projects/{id}/package.zip` → 404 for the owner) and `test_no_standalone_files_stored` (a new build stores no `.standalone/` files).
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_no_download.py -v` — FAIL.
- [ ] **Step 3: Remove** everything listed; run `rg -n "package\.zip|packageUrl|standalone_variants|export_snapshot|Download package|without Zerolag" --glob '!docs/superpowers/**'` — expect no hits outside templates' task skeleton and this plan's own text.
- [ ] **Step 4: Run** `scripts/check py` and `scripts/check ui` — PASS.
- [ ] **Step 5: Commit** `feat: remove the package download; agents run inside Zerolag`

### Task 11: Whole-branch check

**Files:**
- Modify: any test still assuming a chat/io container (`rg -n "zl-deployed-|ensure_image|wait_healthy" services/zerolag/tests` and fix the chat/io ones); `services/zerolag/tests/test_commit_before_response.py` covers the native routes reached through the proxy.

- [ ] **Step 1: Run** `scripts/check` (needs `docker compose -p zerolag up -d testdb`) — expect everything green; fix what isn't, task by task, without weakening a test.
- [ ] **Step 2: Live check (local stack):** `docker compose -p zerolag up -d --build`; build a small chat agent in the Studio, Try it, deploy it (expect `running` in seconds), call `/agents/<slug>/v1/runs` with its key and with a use token, see the run on the Runs page, rate it and see it in the feedback inbox after the sync; deploy an existing container chat agent and confirm its history and memory moved.
- [ ] **Step 3: Run** `uv run python -m zerolag.agents.release_check --yes` against the local stack — report printed, exit 0.
- [ ] **Step 4: Commit** any fixes: `test: chat and io agents are native everywhere`
