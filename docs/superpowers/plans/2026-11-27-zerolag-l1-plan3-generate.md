# Zerolag Level 1 — Plan 3: Generate + check — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a person approves a plan, Zerolag builds a real agent package from a template and runs the plan's examples against the running agent. The person watches real progress. The agent is marked **Ready** only if every case passes; otherwise the person sees in plain words which cases failed.

**Architecture:**
- **Templates:** two repo templates, `templates/chat` and `templates/io`. Each is a small, self-contained FastAPI agent app (REST, MCP, A2A, run history, model via an Anthropic-compatible base URL) rendered with Jinja from the approved PRD.
- **What the model writes:** only *data* slots (`prompt.md`, `tests/cases.yaml`), never code. It does this through builder tools in a generation turn. Server-side checks then run the rendered agent **in-process** (imported from a temp dir, model calls routed to Zerolag's gateway through an ASGI transport with a short-lived `preview` token) and evaluate each case with deterministic checks. Failures go back to the model, for up to 3 fix rounds.
- **Containers come in Plan 4.** Plan 4 runs the same package in containers for preview and deploy.

**Tech Stack:** existing backend (FastAPI, SQLAlchemy/Alembic, Postgres, `anthropic` SDK). New runtime deps for the agent template, all OSI-licensed:
- `jinja2` (BSD)
- `mcp` (MIT, official Python SDK, streamable HTTP)
- `a2a-sdk` (Apache-2.0)
- `sqlalchemy` + `aiosqlite` (MIT)
- `pyyaml` (MIT)
- `jsonschema` (MIT)

**Spec:** `docs/superpowers/specs/2026-11-27-zerolag-level1-design.md` §5.1, §5.2, §5.5, §5.6, and `2026-11-27-zerolag-l1-completion-design.md` (all of it).

## Global Constraints

- **Product name** in user-facing text is **Zerolag**. Code identifiers stay `zerolag`.
- **Level 1 scope is unchanged.** A generated agent is one prompt plus rules on `chat` or `io`: no tools, no knowledge, no memory.
- **The model never writes code.** Slots are `prompt.md` (markdown text, ≤ 8,000 characters) and `tests/cases.yaml` (validated against the case schema). Everything else is rendered from the template and the PRD.
- **The generated package has no Zerolag dependency.**
  - Files: `agent.yaml`, `prompt.md`, `tests/cases.yaml`, `app/…`, `Dockerfile`, `.env.example`, `README.md`, `pyproject.toml`.
  - Env: `MODEL`, `MODEL_API_KEY`, optional `MODEL_BASE_URL`, `AGENT_API_KEY`, optional `DATABASE_URL` (default SQLite).
  - `agent.yaml` names the model as `provider/model` (the PRD's `modelTier.modelId`).
- **Agent API (both templates):**
  - `POST /v1/runs`, which returns `{run_id, status, output}`
  - `GET /v1/runs/{id}`
  - `GET /v1/runs?limit=&cursor=`
  - `GET /health`
  - `chat` also has `POST /v1/conversations` and `POST /v1/conversations/{id}/messages`
  - MCP at `/mcp`: `io` has one tool `run(input)`; `chat` has `send_message(conversation_id?, message)`
  - A2A card at `/.well-known/agent-card.json`, and `message/send` at `/a2a`
  - All of these except `/health` and the agent card require `Authorization: Bearer <AGENT_API_KEY>`
  - All surfaces call one `run()` function, and every call is a recorded run (id, created_at, status succeeded|failed, input, output, model, input/output tokens, latency_ms, error, conversation_id)
- **Case checks are deterministic only:** `contains`, `not_contains`, `regex`, `max_words`, `max_chars`, `json_schema_valid`, `json_path_equals`. Matching is case-insensitive for `contains`/`not_contains`. A failed case is rerun once. Passing on the rerun counts as passed but is marked **flaky**. Failing twice is a failure.
- **The checks after generation run in order** (design §5.5), with each check's status computed by the platform:
  1. `agent.yaml` is valid and matches the PRD
  2. `prompt.md` is present, non-empty, and free of TODO/FIXME/placeholder/lorem
  3. `cases.yaml` parses and covers every PRD example (same count; each case's `example` index maps 1:1)
  4. the template renders and the template's own checks pass
  5. the agent starts (in-process) and `/health` answers
  6. every case passes
- **Fix loop:** at most 3 fix rounds, each round being one model turn that may rewrite slots. Then the build stops with status `build_failed` and a plain list of the failing cases and why. The build never 500s.
- **States:**
  - `approved → building → ready | build_failed`
  - `build_failed → building` on "Try again" (an approve-again action)
  - Changing the plan after `ready` is Plan 4+; in Plan 3, `ready` is terminal except for rebuild
  - Migration 0006 adds `build_failed` to the status CHECK
- **Spend:** generation and case runs use the owner's daily cap through the gateway: a `builder` token for the generation model calls and a `preview` token for the agent's own calls. A 429 cap → `build_failed` with the cap message.
- **No real model calls in default tests.** One opt-in live test builds the refund agent end to end.
- **Build progress stages** (shown to the person, in order):
  1. "Writing the agent's instructions"
  2. "Writing test cases"
  3. "Checking the package"
  4. "Starting the agent"
  5. "Running test cases"
  6. "Ready"

  Each stage has status `waiting|in_progress|completed|failed`. During case runs there are per-case results `{index, input, passed, flaky, failures: [plain sentence]}`.

## Review Focus

1. **A model that writes a prompt that leaks the rules, or ignores them:** cases fail, and the fix loop sends the exact failing checks back. Covered by a scripted test in Task 5.
2. **The model calling `write_slot` with a path outside the slots** (e.g. `app/main.py`): refused with an is_error result, and nothing is written. Test in Task 5.
3. **The person reloading or leaving mid-build:** the build continues server-side (background task, not tied to the request). Progress is persisted and visible on return. Test in Tasks 5 and 6.
4. **Two builds of one project at once** (double approve, or Try again while building): the second gets 409. Test in Task 5.
5. **An `io` agent with a JSON output shape:** `json_schema_valid` checks the output. A malformed model reply → a failed case with a plain sentence ("The reply wasn't valid JSON"), never a crash. Test in Tasks 1 and 4.

---

## File structure

```
templates/chat/{template.yaml, skeleton/**, checks.py, tests/**}
templates/io/{template.yaml, skeleton/**, checks.py, tests/**}
services/zerolag/zerolag/generate/__init__.py
services/zerolag/zerolag/generate/templates.py   load manifests, render(prd, slots) -> dict[path, str]
services/zerolag/zerolag/generate/cases.py       case schema, evaluate(case, output) -> CaseResult
services/zerolag/zerolag/generate/checks.py      static checks 1–4
services/zerolag/zerolag/generate/runner.py      start rendered agent in-process, run cases (rerun once)
services/zerolag/zerolag/generate/models.py      Build, BuildFile ORM
services/zerolag/zerolag/generate/build.py       generation turn tools (write_slot, report_done) + fix loop + stages
services/zerolag/zerolag/generate/routes.py      GET /api/projects/{id}/build, POST /api/projects/{id}/rebuild
services/zerolag/migrations/versions/0006_builds.py
apps/studio/... build progress + ready/failed states + agent overview from real project
```

---

### Task 1: The `io` and `chat` agent templates (REST + run history)

**Files:**
- Create: `templates/{chat,io}/template.yaml`, `templates/{chat,io}/skeleton/**`, `templates/{chat,io}/tests/**`, `templates/conftest.py`
- Modify: root `pyproject.toml` (test path for the templates)

**Interfaces:**
- `template.yaml`:
  - `{name, version: 1, fits, slots: [prompt.md, tests/cases.yaml], test_screen: chat|io, api: v1}`
  - `io` adds `prd_fields: {output_format: text|json, output_schema?: object}`
- **Skeleton:**
  - `app/main.py`: `create_app(settings=None, *, http_client=None) -> FastAPI`. `http_client` is an optional `httpx.AsyncClient` handed to the Anthropic SDK; tests and the Zerolag runner use it.
  - `app/settings.py` reads the env names exactly as listed in Global Constraints.
  - `app/model.py` is the adapter: one `complete(system, messages) -> (text, usage)` using the `anthropic` SDK with `base_url=MODEL_BASE_URL`. The model name is passed as the bare name after `provider/` when the provider is anthropic, else the full `provider/model` id (the Zerolag gateway accepts both).
  - `app/runs.py` holds run storage (SQLAlchemy async; SQLite file `runs.db` by default) and `run(input, conversation_id=None) -> Run`.
  - `app/api.py` holds the REST routes.
  - `Dockerfile`, `pyproject.toml`, `.env.example`, `README.md.j2`, `agent.yaml.j2`.
- **`io` input/output:**
  - input is `{"input": str}`
  - with `output_format: json`, the model is told to answer with JSON only, and the run parses it; a parse failure → run `failed` with error "The reply wasn't valid JSON"
- **`chat`:** conversations are stored in the same DB, and each message is one run with prior messages sent along.
- **Template tests** run each skeleton rendered with a fixture PRD against a fake model (an `httpx.MockTransport`). They cover:
  - auth (401 without the key)
  - `POST /v1/runs` succeeds
  - history pagination
  - `chat` multi-turn sends prior messages
  - `io` JSON parse failure → failed run (Review Focus 5)
  - `/health` without auth
- [ ] **Step 1: Write the template tests.** Run them and see them fail.
- [ ] **Step 2: Implement both skeletons.** Render with Jinja2 `StrictUndefined`.
- [ ] **Step 3: Run** `uv run pytest templates -q`, then ruff.
- [ ] **Step 4: Commit** `feat(templates): chat and io agent templates with REST and run history`.

### Task 2: MCP and A2A surfaces in both templates

**Files:**
- Modify: `templates/*/skeleton/app/{mcp_server.py, a2a.py, main.py}`
- Test: `templates/*/tests/test_mcp_a2a.py`

**Interfaces:**
- **MCP:** use the `mcp` SDK `FastMCP` streamable-HTTP app mounted at `/mcp`. `io` tool `run(input: str) -> str`; `chat` tool `send_message(message: str, conversation_id: str | None) -> {conversation_id, reply}`. Bearer auth via middleware. Each call is a run.
- **A2A:**
  - The card at `/.well-known/agent-card.json` has name, description (PRD job), url, one skill, and security bearer.
  - `POST /a2a` handles JSON-RPC `message/send`, via the `a2a-sdk` server components. If the SDK API makes that heavy, a minimal spec-conformant JSON-RPC handler is acceptable; record that ruling.
  - An A2A `contextId` maps to a chat conversation.
- [ ] **Step 1: Write the tests.**
  - An MCP client session (SDK client over streamable HTTP against the ASGI app) lists the tool and calls it.
  - A2A card fields are present.
  - `message/send` returns the reply text.
  - 401 without the key on `/mcp` and `/a2a`.
  - Each surface creates a run row.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the template tests and ruff.**
- [ ] **Step 4: Commit** `feat(templates): MCP and A2A surfaces`.

### Task 3: Build storage, rendering and static checks

**Files:**
- Create: `generate/{templates,cases,checks,models}.py`, `migrations/versions/0006_builds.py`
- Test: `tests/test_generate_static.py`

**Interfaces:**
- **ORM:**
  - `Build`:
    - `id` (`bld_`), `project_id`, `owner_id`, `prd_version: int`
    - `status: building|ready|build_failed`, `round: int`
    - `stages: JSON`, `cases: JSON`, `error: str|None`
    - `created_at`, `finished_at`
  - `BuildFile`: `build_id`, `path`, `content` (unique `(build_id, path)`).
- **Migration 0006:** adds `build_failed` to `projects.status`.
- **Functions:**
  - `templates.render(prd: PrdView, slots: dict[str, str]) -> dict[str, str]` (all package files).
  - `cases.Case` (pydantic): `{example: int, input: str | list[{role, content}], checks: list[Check]}`, where `Check` is a discriminated union of the 7 kinds.
  - `cases.evaluate(case, output: str) -> list[str]` returns plain-sentence failures, e.g. "The reply doesn't mention 'receipt'", "The reply is 112 words; the limit is 80".
  - `checks.static(prd, files) -> list[CheckResult{name, passed, detail}]` runs checks 1–4.
- [ ] **Step 1: Write failing tests.**
  - `render` produces every package file for both templates, and `agent.yaml` matches the PRD.
  - The placeholder check catches "TODO" and "lorem".
  - A `cases.yaml` missing an example fails check 3 with a plain detail.
  - Each check kind passes and fails with the right sentence.
  - `json_path_equals` on invalid JSON gives a plain failure.
  - Migration drift test.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the full suite and ruff.**
- [ ] **Step 4: Commit** `feat(generate): package rendering, case checks and static checks`.

### Task 4: In-process case runner

**Files:**
- Create: `generate/runner.py`
- Test: `tests/test_generate_runner.py`

**Interfaces:**
- `async def run_cases(app, owner_id, files: dict[str,str], cases: list[Case], on_case) -> list[CaseResult]`:
  - Writes the files to a temp dir and imports `app.main` from it under a unique module name, so no cross-build module caching. (The model writes no code, so this is template code only.)
  - Issues a `preview` model token for the owner. `MODEL_BASE_URL` is the in-process gateway, and `http_client` uses `ASGITransport(app)`.
  - Builds the agent's app with `AGENT_API_KEY` random and `DATABASE_URL` sqlite in the temp dir.
  - Checks `/health` (check 5).
  - Runs each case through `POST /v1/runs` (io) or a conversation (chat; for a list input, sends user turns in order and evaluates the last reply).
  - Reruns a failure once, sets `flaky`, and calls `on_case` after each case.
  - Revokes the token in `finally` (shielded) and cleans up the temp dir.
  - A gateway 429 → raises `CapReached`.
- [ ] **Step 1: Write failing tests** (scripted upstream via `upstream_mock`):
  - all pass
  - one fails then passes → flaky
  - fails twice → failure with sentences
  - io JSON output invalid → a plain failure, no crash (Review Focus 5)
  - token revoked afterwards
  - spend metered under the owner
  - cap → `CapReached`
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the full suite and ruff.**
- [ ] **Step 4: Commit** `feat(generate): run test cases against the rendered agent`.

### Task 5: Generation turn, fix loop and build API

**Files:**
- Create: `generate/build.py`, `generate/routes.py`
- Modify: `builder/routes.py` (approve starts the build), `builder/prompt.py` (a generation section), `app.py`
- Test: `tests/test_generate_build.py`

**Interfaces:**
- **Tools** (generation turn only):
  - `write_slot{path: "prompt.md"|"tests/cases.yaml", content: str}`:
    - any other path → is_error "You can only write prompt.md and tests/cases.yaml." (Review Focus 2)
    - invalid cases.yaml → is_error with the schema errors
  - `report_done{}` runs checks 1–6 and returns the failures to the model as the tool_result; all pass → `ready`.
- **Generation system prompt:**
  - Written fresh. Its inputs are the PRD JSON and the template's `fits`.
  - Asks for a strong agent system prompt that applies every rule, out-of-scope item and tone.
  - Asks for cases that map 1:1 to the PRD examples, using the 7 check kinds.
  - Asks the model to call `report_done` when finished.
- **Fix loop:**
  - ≤ 3 rounds after the first report_done, with ≤ 12 model calls total per build.
  - Then `build_failed`, with `error` = "Some test cases still fail." and the case results kept.
- **Background run:**
  - Approve → status `building`, then `asyncio.create_task` runs the build in its own DB sessions, not tied to the request (Review Focus 3).
  - A per-project build lock: a second build while one runs → 409 "Zerolag is already building this agent." (Review Focus 4).
  - On API startup, any project stuck in `building` (process restart) → `build_failed` with "The build was interrupted — try again."
- **Routes:**
  - `GET /api/projects/{id}/build` → `{status, stages, cases, error, round}` (the latest build; 404 if none).
  - `POST /api/projects/{id}/rebuild` → only from `build_failed` or `ready`; 409 otherwise.
  - The Draft response gains `build: {status, stages, cases, error} | null`.
  - The project list maps statuses for the UI: building → Building, ready → Ready, build_failed → Needs attention.
- [ ] **Step 1: Write failing tests** (scripted model + upstream):
  - The happy path: write prompt and cases → report_done → cases pass → ready, with the stages in order, all completed.
  - A failing case → the fix round rewrites the prompt → ready (Review Focus 1).
  - Always failing → `build_failed` after 3 rounds, with plain case failures.
  - A disallowed path is refused (Review Focus 2).
  - Double build → 409 (Review Focus 4).
  - Interrupted → `build_failed` on startup.
  - Cap during the build → `build_failed` with the cap message.
  - Isolation: another user's build → 404.
  - The build continues after the approve request returns (Review Focus 3).
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the full suite and ruff.**
- [ ] **Step 4: Commit** `feat(generate): generation turn with fix loop and build API`.

### Task 6: App — real build progress, Ready and Needs-attention states

**Files:**
- Modify: `app/(studio)/agents/new/[draftId]/page.tsx`, `components/studio/` (a build progress view; the old prototype one was deleted, so write it fresh in the same design language), `lib/data/creation.ts` (`getBuild`, `rebuild`), agents list/home chips, the approved card (replaced by live progress), `e2e/mock-anthropic.mjs` (generation scripts), `e2e/create.spec.ts`
- Test: e2e

**Interfaces:**
- After approve, the conversation shows the live stage list (polling `GET …/build` every 1.5s while `building`).
- During "Running test cases", each case appears with a pass/fail/flaky mark and its input. Failures show the plain sentences.
- **Ready:** "Your agent is ready — every test case passed." with a primary "Open agent" (→ `/agents/<projectId>`, an overview built from the real project: name, job, template in plain words, model, rules, test cases with results) and a secondary "Back to Agents".
- **build_failed:** a calm card with the failing cases and "Try again" (→ rebuild).
- Agents/Home chips: Building, Ready, Needs attention.
- The agent overview for a real project replaces sample data. Its Test/Deploy/Activity tabs show "Arrives in the next update" until Plans 4–5. The later-level tabs stay as they are.
- [ ] **Step 1: Write failing e2e** (mock scripts the generation turn):
  - Approve → stages progress → cases pass → Ready card → Open agent shows the overview with case results.
  - Failing build → Needs attention card → Try again → Ready.
  - Reload mid-build shows the current progress (Review Focus 3).
  - Agents list chips.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run** the full Playwright suite (3 projects), lint, typecheck and vitest.
- [ ] **Step 4: Commit** `feat(studio): real build progress and ready state`.

### Task 7: Live end-to-end build, Docker, docs

**Files:**
- Modify: `tests/test_live.py`, `services/zerolag/Dockerfile` (copy `templates/`), `docker-compose.yml` if needed, READMEs

- [ ] **Step 1: Add the live test** `test_live_build_refund_agent` (`@pytest.mark.live`). It goes from the in-scope flow → approve → waits for the build (≤ 180s). Assert:
  - status `ready`
  - every case passed
  - builder + preview spend > 0 and < $0.25
- [ ] **Step 2: Rebuild and start the stack.** Run `docker compose -p zerolag up -d --build` and curl-check that the API image contains `templates/` (a build runs in the container).
- [ ] **Step 3: Update the READMEs** (templates, how builds and checks work, the package layout).
- [ ] **Step 4: Run all suites.** The controller runs the live build once.
- [ ] **Step 5: Commit** `chore: templates in the API image; docs`.

## Done when

- All suites pass, and the live build of the refund agent reaches Ready with every case passing.
- In Docker at :3000, a person can describe an agent → approve → watch the real build → see Ready (or a plain failure list with Try again) → open the agent overview with the case results.
