# Zerolag Level 1 — Plan 2: Builder + sign-in — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A signed-in person describes an agent in Zerolag Agent Studio, and a real builder (Claude Sonnet 5.5 through the Zerolag gateway) asks the questions that matter, shows a checklist, and writes the compact PRD. The person approves it or asks for changes, which produces a new version. Anything beyond Level 1 is declined with the capability list.

**Architecture:**
- **Backend:** a `builder` package in `services/zerolag` stores projects, the conversation and immutable PRD versions in Postgres. It runs a tool-using loop on the Anthropic Messages API. The loop calls the Zerolag gateway in-process (httpx ASGI transport), using a short-lived per-turn `builder` model token, so every builder call is metered and capped like any other.
- **Frontend:** the Studio app talks to the API same-origin through Next.js rewrites of `/api/*`. Its `lib/data` creation, auth and agents functions swap sample data for API calls, and the screens barely change, because the API returns the app's existing `Draft`/`Prd` shapes.
- **E2E tests:** they run the real API against a scripted mock of Anthropic.

**Tech Stack:** existing — FastAPI, SQLAlchemy/Alembic, Postgres, the official `anthropic` Python SDK (it becomes a runtime dependency of the API), Next.js app, Playwright, vitest.

**Spec:** `docs/superpowers/specs/2026-11-27-zerolag-l1-completion-design.md` (read all of it), with `2026-11-27-zerolag-level1-design.md` §5.1–5.4 and §5.12 (states, compact PRD, builder, tiers) and `2026-11-27-zerolag-studio-ui-design.md` §5.4 (PRD panel).

## Global Constraints

- **Product name:** **Zerolag** in user-facing text. Code identifiers stay `zerolag`.
- **Level 1 scope is enforced:**
  1. The builder system prompt contains the capability list from `GET /api/capabilities`.
  2. Requests beyond Level 1 get a short "can't do that yet" reply with that list, plus an offer to build the closest Level 1 version.
  3. The PRD schema rejects unknown fields (`extra="forbid"`), and `template ∈ {chat, io}`.
- **Capability list text** (the "Not yet" items and levels are exactly as spec §2):
  - can build: "Chat agents and one-shot input → output agents, each driven by one prompt and a set of rules."
  - checked: "Every agent is tested against example cases from its plan before it's marked ready."
  - use: "Deployed agents get a REST API, an MCP server and an A2A agent card, behind an API key."
  - history: "Every run is recorded with its cost."
  - models: the labels of enabled, routable catalog models.
- **Builder model:** `anthropic/claude-sonnet-5-5`, configurable through `ZEROLAG_BUILDER_MODEL`. Agent tier: the complexity facts in the PRD → `pick_tier` → `resolve_tier` with Anthropic preferred. The user may override small↔standard; `large` is never offered.
- **Project states (server-owned):** `conversing → prd → approved`. In this plan nothing moves past `approved`; Plan 3 adds `building`/`ready`. Any action in the wrong state gets a 409 `{"detail": "<plain sentence>"}`.
- **PRD versions are immutable.** Request changes = a user message while in `prd`, which produces version n+1 with `changed` computed server-side by field diff. Approve locks the latest version.
- **Builder turn limits:** at most 6 model calls per turn and at most 2 invalid-PRD retries. Then a plain-English assistant message: "I couldn't put the plan together — try rephrasing what you need." The turn never 500s.
- **Model spend:** a gateway 429 (daily cap) during a builder turn becomes the assistant message "You've reached today's spend limit of $X. It resets at 00:00 UTC.", and the project state is unchanged.
- **Same origin:** the app calls only relative `/api/*`. Next.js `rewrites` forward to `API_URL` (dev default `http://localhost:8000`; in Docker `http://api:8000`, baked at build time as a build arg).
- **Sample data is removed for wired screens:** auth, agents list, home recent agents and creation. Agents shown are the user's projects. The other screens keep sample data until Plans 3–5, except that beyond-Level-1 surfaces show the "Coming in a later level" panel.
- **Templates (starter prompts) become Level-1-feasible:**
  - Customer FAQ assistant (chat)
  - Writing assistant (chat)
  - Ticket classifier (io)
  - Meeting-notes summarizer (io)
- **No real model calls in default test runs.** The live builder smoke is opt-in (`ZEROLAG_LIVE=1`) and run once with the user's OK.

## Review Focus

1. **Out-of-scope requests mid-conversation:** a request beyond Level 1 after a plan exists ("also make it email customers") gets the decline-with-list reply and no new PRD version. Tested with a scripted model reply in Task 3, plus live in Task 5.
2. **A double-submitted message or approve** (double click or a retried request) never runs two builder turns or approves twice. A per-project lock plus state check returns 409 for the second. Tests: Tasks 3 and 4.
3. **Model failure mid-turn** (gateway 5xx, timeout or daily cap): the user's message is kept, an honest assistant message is added, state is unchanged, and the composer works again. Tests: Task 3 and Task 7 (e2e).
4. **Session expiry while in the app:** any `/api` 401 sends the user to `/sign-in?next=<path>`, and they return to where they were after signing in. Test: Task 6.
5. **Another user's project id** in the URL → a 404 page, never data (isolation sweep). Test: Task 4.

---

## File structure

```
services/zerolag/zerolag/builder/__init__.py
services/zerolag/zerolag/builder/capabilities.py   capability list (catalog-derived models) + GET /api/capabilities
services/zerolag/zerolag/builder/models.py         Project, PrdVersion ORM
services/zerolag/zerolag/builder/prd.py            PRD pydantic schema, complexity → tier, field diff
services/zerolag/zerolag/builder/prompt.py         builder system prompt (written fresh for Zerolag)
services/zerolag/zerolag/builder/tools.py          tool definitions + handlers (ask_question, show_summary, submit_prd)
services/zerolag/zerolag/builder/loop.py           one builder turn: model calls via gateway, tool dispatch, limits
services/zerolag/zerolag/builder/client.py         in-process gateway client with ephemeral builder token
services/zerolag/zerolag/builder/routes.py         /api/projects… endpoints, Draft-shaped responses
services/zerolag/migrations/versions/0005_projects.py
services/zerolag/tests/test_capabilities.py, test_prd.py, test_builder_loop.py, test_projects_api.py, test_live.py (+ builder smoke)
apps/studio/next.config.ts                         rewrites /api/* → API_URL
apps/studio/lib/api.ts                             fetch wrapper (same-origin, JSON, 401 → sign-in redirect)
apps/studio/lib/data/{auth,creation,agents,capabilities}.ts   API-backed
apps/studio/components/studio/later-level.tsx      "Coming in a later level" panel
apps/studio/e2e/mock-anthropic.mjs                 scripted Anthropic Messages mock for e2e
apps/studio/playwright.config.ts                   webServers: mock (4010), API (8100, test DB), Next (3100)
docker-compose.yml                                 studio build arg API_URL=http://api:8000
```

---

### Task 1: Capability list

**Files:**
- Create: `builder/__init__.py`, `builder/capabilities.py`
- Modify: `app.py` (include the router)
- Test: `tests/test_capabilities.py`

**Interfaces:**
- Produces:
  - `Capabilities` (pydantic) with fields `can_build: str`, `checked: str`, `use: str`, `history: str`, `models: list[str]`, `not_yet: list[{feature: str, level: str}]`.
  - `capabilities(catalog, keys) -> Capabilities`. `models` holds the labels of models that are enabled and routable, in catalog order.
  - `capability_text(c) -> str` is the plain-text block the prompt and the decline reply use. It is a bulleted "I can build:" list followed by "Not yet:" with the levels.
  - `GET /api/capabilities` is **public** (add it to the route-sweep public exemptions) and returns `Capabilities` JSON.
- `not_yet`, exactly, in this order:

  | feature | level |
  |---|---|
  | Tools and web search | Level 2 |
  | Long-running tasks | Level 3 |
  | Documents and knowledge | Level 4 |
  | App integrations (Gmail, Slack…), schedules and approvals | Level 5 |
  | Memory across conversations | Level 6 |
  | Learning from feedback | Level 7 |
  | Teams of agents | Level 8 |
  | Finding new skills on its own | Level 9 |
  | Voice agents | a later release |

- [ ] **Step 1: Write failing tests.**
  - `test_capabilities_models_are_routable`: with the fixture keys (anthropic + openai), `models` == the 5 enabled labels.
  - `test_capabilities_endpoint_public`: no cookie → 200 with the exact `not_yet` list.
  - `test_capability_text_mentions_every_not_yet_item`.
  - The route sweep still passes with the exemption.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(builder): Level 1 capability list`.

### Task 2: Projects, PRD versions, PRD schema and tier

**Files:**
- Create: `builder/models.py`, `builder/prd.py`, `migrations/versions/0005_projects.py`
- Modify: `db.py` (`import_all_models`)
- Test: `tests/test_prd.py`; the drift test must pass

**Interfaces:**
- **ORM `Project`:**
  - `id` (`prj_`), `owner_id` FK→users CASCADE (indexed), `title: str`, `prompt: str`
  - `status: str`, with a CHECK constraint `status IN ('conversing','prd','approved','building','ready')` (Plan 3 states are included now so no later migration is needed)
  - `messages: JSON` (the UI messages list), `transcript: JSON` (the Anthropic-format history)
  - `created_at`, `updated_at`
- **ORM `PrdVersion`:** `id` (`prd_`), `project_id` FK CASCADE (indexed), `owner_id` (indexed), `version: int` (unique per project), `data: JSON`, `created_at`, `approved_at: datetime | None`.
- **`Prd` (pydantic):**
  - `extra="forbid"`; aliases are camelCase on output (`outOfScope`, `modelTier`).
  - Fields:
    - `name: str` (1–60 characters)
    - `job: str` (≤ 240)
    - `template: Literal["chat","io"]`
    - `input: str`, `output: str`
    - `rules: list[str]` (1–10 items)
    - `out_of_scope: list[str]` (0–8)
    - `tone: str`
    - `examples: list[Example]` (3–5), where `Example = {input: str, checks: list[str]}` (1–4 checks, plain-language)
    - `complexity: Complexity`, where `Complexity` has the 6 booleans of `models_catalog.router.Complexity`
  - The server adds `model_tier: {tier, reason, model_id}` and `version`. Clients never set them.
- `tier_for(prd, catalog, keys, override: Literal["small","standard"] | None) -> ModelTier`:
  - `pick_tier(complexity)`, unless overridden
  - `resolve_tier` with `prefer_provider="anthropic"`
  - `reason`: "Fast and low-cost — a short, single-purpose job." for small, and "Smarter, costs more — <first true complexity fact in plain words>." for standard
- `diff_fields(old, new) -> list[str]`, using camelCase names that match the UI `PrdField`.
- [ ] **Step 1: Write failing tests.**
  - `test_prd_rejects_unknown_fields`: `{"tools": [...]}` → ValidationError.
  - `test_prd_template_values`.
  - `test_prd_example_bounds` (2 examples → error).
  - `test_tier_small_default`, `test_tier_standard_reason_mentions_fact` (e.g. `high_stakes` → "…gives advice where mistakes matter").
  - `test_override_to_standard`.
  - `test_diff_fields` (rules changed → `["rules"]`).
  - `test_migrations_match_models`.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(builder): projects, immutable PRD versions, PRD schema and tier`.

### Task 3: The builder loop

**Files:**
- Create: `builder/prompt.py`, `builder/tools.py`, `builder/client.py`, `builder/loop.py`
- Modify: `services/zerolag/pyproject.toml` (move `anthropic` to the runtime dependencies), `config.py` (`builder_model`)
- Test: `tests/test_builder_loop.py`

**Interfaces:**
- **Tools, as JSON schemas** (strict, `additionalProperties: false`):
  - `ask_question{question: str, options: [{id: str, label: str}] (2–4), allow_other: bool}` → appends an assistant message with `question` and **ends the turn**.
  - `show_summary{intro: str, items: [str] (2–5)}` → appends an assistant message with `text=intro` and `checklist=items`. The turn continues with the tool_result "shown".
  - `submit_prd{…Prd fields…}`:
    - Validation errors go back to the model as an `is_error` tool_result, and the turn continues (≤ 2 retries).
    - Valid input stores `PrdVersion` n+1 (with `changed` from the diff when n ≥ 1), sets status `prd`, appends the assistant message "Here's the plan. Have a look and approve it, or ask for changes." and **ends the turn**.
    - Valid only in state `conversing` or `prd`.
- **`client.py`:** `async with builder_client(app, db, owner_id) as client:` yields `anthropic.AsyncAnthropic(base_url="http://zerolag.internal/gateway", api_key=<ephemeral zlm_>, http_client=httpx.AsyncClient(transport=ASGITransport(app=app)), max_retries=0)`. It issues a `purpose="builder"` token named "Builder session" before the turn and revokes it in `finally`. Builder tokens are hidden from `GET /api/model-tokens` (only `dev` tokens are listed there).
- **`prompt.py`:** `system_prompt(capability_text) -> str`. Written fresh. It must state:
  - the role: the Zerolag builder for non-technical people
  - plain language only
  - ask only questions that change the result, at most 3, with options
  - use show_summary once you understand the request
  - then submit_prd
  - examples must have checkable checks
  - **if a request needs anything outside the list, say "I can't build that yet." in one sentence, give the "I can build" list and the relevant "Not yet" items, and offer the closest Level 1 version; never submit a PRD that pretends to do it**
  - in `prd` state, treat user messages as change requests unless they are out of scope
- **`loop.py`:** `async def run_turn(app, db, project: Project, user_text: str) -> Project`.
  - Appends the user message (UI and transcript). Calls the model with `tools` and `max_tokens=4000`.
  - Dispatches tool_use blocks in order, with text blocks becoming assistant messages.
  - Stops on: a turn-ending tool, `end_turn` with text, or the limits.
  - Maps failures per Global Constraints: gateway 429 → the cap message; other errors → "Something went wrong on my side — try again."
  - Commits. A per-project `asyncio.Lock` (a dict keyed by project id) plus a state check rejects a concurrent turn with `BusyError`.
- [ ] **Step 1: Write failing tests.** Use `upstream_mock` scripting Anthropic responses; the gateway → upstream path is real.
  - `test_turn_asks_question_and_stops`: the model returns `tool_use ask_question` → the project has a question message, and status stays `conversing`.
  - `test_summary_then_question` (two tool_uses in one response, or across 2 calls).
  - `test_submit_valid_prd_sets_prd_state`: version 1 is stored, status is `prd`, the plan message is appended.
  - `test_invalid_prd_retried_then_gives_up`: 3 invalid submits → the "couldn't put the plan together" message, status unchanged, ≤ 6 calls.
  - `test_change_request_creates_v2_with_changed`.
  - `test_out_of_scope_reply_creates_no_prd` (Review Focus 1): in `prd` state the model replies with text only (the scripted decline) → no v2.
  - `test_daily_cap_message` (Review Focus 3): the mock returns 429 → the cap message, the user message kept, the state unchanged.
  - `test_gateway_error_message`.
  - `test_builder_token_revoked_after_turn` and `test_builder_tokens_hidden_from_list`.
  - `test_builder_spend_metered`: a UsageEvent exists for the owner with the builder model.
  - `test_concurrent_turn_rejected` (Review Focus 2).
  - `test_system_prompt_contains_capabilities`.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(builder): tool-using builder loop through the metered gateway`.

### Task 4: Projects API

**Files:**
- Create: `builder/routes.py`
- Modify: `app.py`, `tests/test_route_sweep.py` (isolation cases)
- Test: `tests/test_projects_api.py`

**Interfaces** (all routes require login and are owner-scoped through `OwnerScope`). A project serializes to the app's `Draft` shape: `{id, prompt, title, status, messages, prd (latest version with camelCase fields + version + changed + modelTier), createdAt, updatedAt}`.
- `POST /api/projects {prompt?: str}` → 201 Draft. With a prompt, the first turn runs. Otherwise the project is empty.
- `GET /api/projects` → list `{id, title, status, updatedAt}`, newest first.
- `GET /api/projects/{id}` → Draft.
- `POST /api/projects/{id}/messages {text}` → Draft (runs a turn; `BusyError` → 409 "The builder is still working on your last message."; status `approved` → 409 "This plan is approved. Start a new agent to make changes.").
- `POST /api/projects/{id}/approve {modelTier?: "small"|"standard"}` → Draft. This sets `approved_at` on the latest version and status `approved`. With an override it records the tier change in the version as a new version n+1 with `changed: ["modelTier"]`, then approves. Wrong state → 409.
- Titles come from the PRD name once one exists; otherwise from the first 60 characters of the prompt.
- [ ] **Step 1: Write failing tests.**
  - A create-with-prompt flow, list, get, message, approve.
  - Approve twice → the second gets 409 (Review Focus 2).
  - Message after approve → 409.
  - Isolation: user B gets 404 on A's project for get, messages and approve. Add these to `ISOLATION_CASES` (Review Focus 5).
  - Unauthenticated → 401 (sweep).
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(builder): projects API`.

### Task 5: Live builder smoke

**Files:**
- Modify: `tests/test_live.py`

- [ ] **Step 1: Add the live tests** `test_live_builder_in_scope` and `test_live_builder_out_of_scope` (`@pytest.mark.live`). They use real provider keys (same pattern as the existing live tests) and a test user.
  - **In scope:** "Build an agent that answers questions about our refund policy: 30 days, unused items, receipt needed." Loop: answer any question with its first option, up to 4 turns, until status `prd`. Assert:
    - the PRD validates and `template == "chat"`
    - ≥ 3 examples
    - total builder spend > 0 and < $0.10
  - **Out of scope:** "Build an agent that reads my Gmail every morning and replies to customers." Assert:
    - after one turn there is no PRD
    - the last assistant message contains "can't" (case-insensitive) and at least one of "Gmail", "integrations", "Level 5"
    - it lists "Chat agents"
- [ ] **Step 2: Confirm the tests are collected and skipped by default.** The controller runs them once with the user's OK.
- [ ] **Step 3: Commit** `test(builder): live in-scope and out-of-scope smoke`.

### Task 6: App: same-origin API, real sign-in, session guard

**Files:**
- Create: `apps/studio/lib/api.ts`, `apps/studio/lib/data/auth.ts`
- Modify: `next.config.ts` (rewrites), the sign-in, sign-up and sign-out paths (user menu), `app/(studio)/layout.tsx` (guard), `e2e/fixtures.ts`, `playwright.config.ts`
- Create: `e2e/mock-anthropic.mjs`
- Test: `e2e/auth.spec.ts`; update `shell.spec.ts`

**Interfaces:**
- `api<T>(path, {method, body}) -> Promise<T>`:
  - Relative `/api/...`, JSON, `credentials: "same-origin"`.
  - Throws `ApiError {status, detail}`.
  - On 401 (except on `/api/auth/*`), `location.assign("/sign-in?next=" + encodeURIComponent(path + search))`.
- `lib/data/auth.ts`: `signUp(email, password)`, `signIn`, `signOut`, `me()`.
- Sign-up keeps the "Full name" field, stored client-side for display (the API has no name field).
- Errors:
  - 409 → "An account with this email already exists"
  - 401 → "Email or password is incorrect"
  - 429 → the API's detail
- Sign-in honours `?next=`. Google and GitHub buttons show a toast "Google sign-in is coming in a later release" (no real OAuth in Level 1).
- The studio layout calls `me()` once. On 401 → `/sign-in?next=…` (Review Focus 4). The user menu shows the real email.
- **Playwright** runs three `webServer`s:
  1. `node e2e/mock-anthropic.mjs` on 4010. It answers `POST /v1/messages` from a scripted table keyed by the last user message (see Task 7). It must support non-streaming only.
  2. The API on 8100: `uv run --package zerolag uvicorn zerolag.app:create_app --factory --port 8100`, with env `ZEROLAG_DATABASE_URL` = the test database, `ZEROLAG_ANTHROPIC_BASE_URL=http://localhost:4010`, `ANTHROPIC_API_KEY=test`. Migrations run first via `alembic upgrade head`; truncation goes through a test-only fixture route **not** used; tests use fresh unique emails instead.
  3. Next on 3100 with `API_URL=http://localhost:8100`.
- [ ] **Step 1: Write failing tests.**
  - `signup → lands on onboarding; me shows email`.
  - `sign in with wrong password shows the error`.
  - `sign out then /home redirects to /sign-in?next=%2Fhome; signing in returns to /home` (Review Focus 4).
  - `google button shows coming-later toast`.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the auth and shell specs (3 projects), lint, typecheck and vitest.
- [ ] **Step 5: Commit** `feat(studio): real sign-in through the Zerolag API`.

### Task 7: App: real creation flow, agents list, templates

**Files:**
- Modify: `lib/data/creation.ts`, `lib/data/agents.ts`, `lib/data/templates.ts` (+ `lib/sample` removals), `app/(studio)/agents/new/**`, `app/(studio)/agents/page.tsx`, `app/(studio)/home/page.tsx`, `components/studio/{prd-panel,build-progress,conversation}.tsx`, `e2e/mock-anthropic.mjs`
- Test: rewrite `e2e/create.spec.ts` and `e2e/home.spec.ts` against the mock; vitest data tests for the removed sample paths are deleted or updated

**Interfaces:**
- **Creation functions** keep their names and map to the API:
  - `createDraft(prompt)` → `POST /api/projects`
  - `getDraft` → GET
  - `advanceDraft(id, reply)` → `POST …/messages {text: reply}` (an answered question sends the option label; skip sends "Skip")
  - `approvePrd(id, tierOverride?)` → `POST …/approve`
- `getBuild`/`finishDraft` are not used in this plan. After approval the panel closes, and the conversation shows an "approved" card: "Plan approved. Building and testing agents arrives in the next update of Zerolag." It has a "Back to Agents" link and no fake progress.
- Add `"approved"` to `DraftStatus`.
- The PRD panel's model line shows the server's `modelTier.reason`, with a small/standard switch (sent as `tierOverride` on approve).
- While a turn runs, the composer is busy and a "Thinking…" status line shows. Errors (409, 5xx) → the API detail as a toast, and the composer is re-enabled (Review Focus 3).
- **Agents list and Home recent agents** = `GET /api/projects` mapped to rows. Status chip: conversing/prd → Draft, approved → "Approved". Rows link to `/agents/new/<id>`. Sample agents are removed from these screens. The empty state is "No agents yet — describe one on Home".
- **Templates** become the 4 Level-1-feasible starter prompts (Global Constraints) on Home and the Templates page. Onboarding step 2 uses them too.
- **`mock-anthropic.mjs` scripts:**
  - first user message contains "support" → `show_summary` (3 items) + `ask_question` (tone: Friendly/Professional/Concise)
  - answer → `submit_prd` (a valid chat PRD)
  - "Make it more formal" → `submit_prd` with changed `tone`
  - message containing "Gmail" → a text-only decline that includes the capability-style list
  - "MOCK_500" → HTTP 500
  - "MOCK_CAP" → 429 `rate_limit_error`

  The mock must return a valid Anthropic Messages response with `usage`.
- [ ] **Step 1: Write failing tests** (e2e against the mock + real API).
  - The full flow: sign up → Home → describe → checklist + question → choose Friendly → PRD panel v1 → Request changes "Make it more formal" → v2 with tone highlighted → Approve → approved card → Agents lists it as Approved.
  - Out-of-scope: "Build an agent that reads my Gmail" → the decline text is shown, no PRD panel.
  - Model error: "MOCK_500" → a toast, the message kept, the composer usable (Review Focus 3).
  - Double approve → one approval (Review Focus 2).
  - Refresh mid-conversation keeps everything (state comes from the API).
  - Another user's project URL → the 404 page (Review Focus 5).
  - Templates show the 4 Level 1 prompts.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full Playwright suite (3 projects), lint, typecheck and vitest.
- [ ] **Step 5: Commit** `feat(studio): real builder conversation, agents list and Level 1 templates`.

### Task 8: App: "Coming in a later level" everywhere beyond Level 1

**Files:**
- Create: `components/studio/later-level.tsx`, `lib/data/capabilities.ts`
- Modify: the agent tabs knowledge/tools/browser/skills/memory/schedule pages, `app/(studio)/integrations/page.tsx`, `components/studio/composer.tsx` (chips), the overview capability cards
- Test: `e2e/later-level.spec.ts`; remove or trim the specs for the replaced sample screens (`capabilities-a`, the memory/schedule parts of `capabilities-b`, the integrations parts of `global-pages`)

**Interfaces:**
- `getCapabilities()` → `GET /api/capabilities`, cached per session.
- `<LaterLevel feature="Documents and knowledge" level="Level 4" />` is a calm `EmptyState`-style panel:
  - heading "<feature> are coming in <level>"
  - the line "Right now Zerolag can build:"
  - the 4 can-build lines and the models
  - a muted "Not yet" list with levels
  - no primary action
- The 6 agent tabs render it. The Integrations page renders it (feature "App integrations", Level 5).
- **Composer chips:**
  - Attach, Knowledge, Tools, Browser, Skills and Schedule are disabled with tooltips ("Documents arrive in Level 4", etc.). Disabled chips stay focusable (`aria-disabled`) so the tooltip is reachable.
  - Only free-text input remains active.
- Overview cards for those capabilities say "Later level" with a muted chip.
- [ ] **Step 1: Write failing tests.**
  - Each of the 6 tabs plus Integrations shows the panel with its feature and level, and the can-build list (from the API).
  - The composer chips are aria-disabled with the right tooltip text.
  - Axe on the panel in both themes.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite, lint and typecheck.
- [ ] **Step 5: Commit** `feat(studio): honest later-level panels for features beyond Level 1`.

### Task 9: Docker wiring, README, sweep

**Files:**
- Modify: `docker-compose.yml` (studio build arg `API_URL=http://api:8000`; studio `depends_on` api), `apps/studio/Dockerfile` (ARG API_URL before build), `services/zerolag/Dockerfile` if the API needs `anthropic`, both READMEs, `e2e/sweep.spec.ts` (sign in first; routes updated)

- [ ] **Step 1: Update the sweep.**
  - It signs up once in `beforeAll` and stores the session state.
  - Route list: drop the sample agent tab routes for agents that no longer exist. Add one real project created via the mock. Keep the landing, auth, onboarding, home, agents, templates, integrations (later-level), usage, settings and kit routes.
  - Every check runs as before.
- [ ] **Step 2: Rebuild and start the stack.** Run `docker compose up -d --build`, then check:
  - `curl localhost:3000` → 200
  - signing up through `curl` against `localhost:3000/api/auth/signup` (same-origin through the Next rewrite) → 201
  - `localhost:3000/api/capabilities` → the list
- [ ] **Step 3: Update the READMEs:**
  - how to try the real builder (needs `ANTHROPIC_API_KEY` in `.env`)
  - what's beyond Level 1
  - the e2e setup (mock + API + Next ports)
- [ ] **Step 4: Run everything:**
  - API pytest + ruff
  - Studio lint, typecheck, vitest
  - the full Playwright suite
- [ ] **Step 5: Commit** `chore: wire Studio to the API in Docker; docs`.

## Done when

- All suites pass. The live builder smoke (in scope and out of scope) has passed once with the user's OK.
- In Docker at `http://localhost:3000`, a new user can:
  - sign up
  - describe an agent and get real questions and a real plan
  - request changes (v2) and approve
  - ask for Gmail and get "I can't build that yet" with the list
  - see the agent listed as Approved
