# Zerolag Level 1–2 hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a builder eval suite, give deployed agents only a share of the owner's daily cap, add one local `check` command, and add a short root `CLAUDE.md`.

**Architecture:** The cap split is one helper in `zerolag/proxy/limits.py` that both gateways call. The eval suite is a small package `zerolag/evals/` (case loading, scoring, a driver that talks to an in-process app over HTTP the way `tests/test_live.py` does) plus a YAML case file; it runs on demand against its own database. `scripts/check` is a bash script.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async, Postgres, pydantic, PyYAML, pytest; Next.js Studio (vitest); bash.

**Spec:** `docs/superpowers/specs/2026-11-29-zerolag-l2-hardening-design.md`

## Global Constraints

- Branch from `main` after `feat/l2-tool-agents` is merged (it carries Level 2 steps 2–3); if it isn't merged yet, branch from `feat/l2-tool-agents`. Work in a worktree under `.worktrees/`.
- Product name "Zerolag" in user-facing text; code, env vars and paths stay lowercase `zerolag`.
- Settings use the `ZEROLAG_` env prefix (`zerolag/config.py`).
- Agent share setting: `agent_share_of_cap: Decimal = Decimal("0.60")`, valid `0 < share <= 1`.
- Agent refusal text, exactly: `Today's spend limit for deployed agents ($3.00) is reached. It resets at 00:00 UTC.` (amount formatted `{:.2f}`).
- Total-cap refusal text is unchanged: `Daily spend limit of $5.00 reached. It resets at 00:00 UTC.`
- The total cap is checked before the agent share, so an agent over both gets the total-cap sentence.
- Eval pass bar: `pass_rate >= 0.85` and every `decline` case passes. Default `max_turns` 5, default `max_cost_usd` 0.15.
- Eval database: `ZEROLAG_EVAL_DATABASE_URL`, default `postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_eval`; never the dev database.
- Decline marker: the assistant text after the person's last message starts with `I can't build that yet.`
- Opus and every large-tier model stay disabled; `--model` accepts only models the catalog enables.
- No new dependencies.
- Commit style: Conventional Commits (`feat(scope): …`), ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Everything stays local; push only when the user asks.

## Review Focus

1. **Agent tokens only.** Builder, preview and dev token spend must never count toward the agent share. A preview (Test tab) of an agent shares its `agent_id` but not its purpose. Test: Task 2 `test_agent_spent_today_counts_only_agent_tokens`.
2. **Tool gateway parity.** An agent over its share is refused by the tool gateway as well as the model gateway, with the same sentence. Test: Task 3 `test_tool_gateway_refuses_agent_over_share`.
3. **Builder still works after agents stop.** With agent spend at its share, a builder-token call still goes through. Test: Task 3 `test_builder_token_passes_when_agents_used_their_share`.
4. **Eval never touches the dev database.** A URL ending in `/zerolag` (the dev DB) is refused. Test: Task 6 `test_refuses_dev_database_url`.
5. **A builder that never asks and never plans.** A project left with no open question and no plan must score as `stuck`, not crash or loop. Test: Task 6 `test_outcome_stuck_when_no_question_and_no_plan`.

---

### Task 1: `scripts/check`

**Files:**
- Create: `scripts/check` (executable)

**Interfaces:**
- Produces: `scripts/check [all|py|ui]`, default `all`. Later tasks run `scripts/check py` as their final verification.

- [ ] **Step 1: Write `scripts/check`**

`#!/usr/bin/env bash`, `set -euo pipefail`, `cd` to the repo root (`$(dirname "$0")/..`). A `step NAME CMD…` function prints `==> NAME`, runs the command, and on failure prints `check failed at: NAME` and exits 1. Steps, in order:

| Name | Command |
|---|---|
| ruff check | `uv run ruff check services templates` |
| ruff format | `uv run ruff format --check services templates` |
| service tests | `(cd services/zerolag && uv run pytest -q)` |
| template tests | `uv run pytest templates -q` |
| studio lint | `(cd apps/studio && npm run -s lint)` |
| studio typecheck | `(cd apps/studio && npm run -s typecheck)` |
| studio tests | `(cd apps/studio && npm run -s test)` |

`py` runs the first four, `ui` the last three; any other argument prints usage and exits 2. Before the service tests, if `pg_isready -h localhost -p 5432` is available and fails, stop with `Postgres isn't running: docker compose -p zerolag up -d postgres`. End with `check passed`.

- [ ] **Step 2: Run it**

Run: `scripts/check`
Expected: every step prints, ending `check passed`. If a step fails on the untouched tree, stop and report it. Don't fix unrelated code in this task.

- [ ] **Step 3: Commit**

```bash
chmod +x scripts/check
git add scripts/check
git commit -m "chore: scripts/check runs every local check in one go"
```

---

### Task 2: Agent share of the cap — limits

**Files:**
- Modify: `services/zerolag/zerolag/config.py` (beside `default_daily_cap_usd`)
- Modify: `services/zerolag/zerolag/proxy/limits.py`
- Test: `services/zerolag/tests/test_limits.py`, `services/zerolag/tests/test_config.py`

**Interfaces:**
- Produces (in `zerolag/proxy/limits.py`):
  - `agent_cap(cap: Decimal, settings: Settings) -> Decimal`: `(cap * settings.agent_share_of_cap).quantize(Decimal("0.01"))`.
  - `agent_cap_sentence(cap: Decimal) -> str`: the agent refusal text from Global Constraints.
  - `async agent_spent_today(db: AsyncSession, owner_id: str, now: datetime) -> Decimal`: model plus tool spend since 00:00 UTC from tokens with `purpose == "agent"`, quantized like `spent_today`.
  - `async spend_refusal(db: AsyncSession, token: ModelToken, user: User, settings: Settings, now: datetime) -> str | None`: total cap reached → `cap_sentence(cap)`; else `token.purpose == "agent"` and agent spend reached → `agent_cap_sentence(agent_cap(...))`; else `None`.

- [ ] **Step 1: Write the failing tests**

In `test_config.py`:
- `test_agent_share_default_and_bounds`: `Settings(_env_file=None).agent_share_of_cap == Decimal("0.60")`. `Settings(_env_file=None, agent_share_of_cap=Decimal("0"))` and `…=Decimal("1.01")` raise `ValidationError`. `Decimal("1")` is accepted.

In `test_limits.py`, reusing `_event`/`_setup` (add a `purpose` parameter to `_setup`, default `"agent"`):
- `test_agent_cap_rounds_to_cents`: `agent_cap(Decimal("5.00"), settings) == Decimal("3.00")`; with share `0.333`, `agent_cap(Decimal("1.00"), s) == Decimal("0.33")`.
- `test_agent_spent_today_counts_only_agent_tokens`: one owner with an `agent` token (cost 1), a `preview` token with the same `agent_id` (cost 2) and a `builder` token (cost 4), plus a `ToolEvent` on the agent token (cost 0.5), all today. Expect `agent_spent_today == Decimal("1.500000")` and `spent_today == Decimal("7.500000")`.
- `test_spend_refusal_order`: cap 5, share 0.6.
  - Agent spend 3 → agent token gets `agent_cap_sentence(Decimal("3.00"))`, builder token gets `None`.
  - Add builder spend 2 (total 5) → both tokens get `cap_sentence(Decimal("5.00"))`.
- `test_agent_cap_sentence_text`: `agent_cap_sentence(Decimal("3")) == "Today's spend limit for deployed agents ($3.00) is reached. It resets at 00:00 UTC."`

- [ ] **Step 2: Run to verify they fail**

Run: `cd services/zerolag && uv run pytest tests/test_limits.py tests/test_config.py -q`
Expected: FAIL (ImportError on `agent_cap`, missing setting).

- [ ] **Step 3: Implement**

`agent_share_of_cap: Decimal = Field(default=Decimal("0.60"), gt=0, le=1)` in `Settings`. Add the four functions to `limits.py`. `agent_spent_today` joins `ModelToken` on `table.token_id` for both `UsageEvent` and `ToolEvent`, the same way `requests_last_minute` does.

- [ ] **Step 4: Run to verify they pass**

Run: `cd services/zerolag && uv run pytest tests/test_limits.py tests/test_config.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add services/zerolag/zerolag/config.py services/zerolag/zerolag/proxy/limits.py services/zerolag/tests/test_limits.py services/zerolag/tests/test_config.py
git commit -m "feat(limits): deployed agents get a share of the daily cap"
```

---

### Task 3: Both gateways enforce the agent share

**Files:**
- Modify: `services/zerolag/zerolag/proxy/routes.py:111-120` (the cap block)
- Modify: `services/zerolag/zerolag/tools/routes.py:156-159` (the cap block)
- Test: `services/zerolag/tests/test_proxy.py`, `services/zerolag/tests/test_tools_gateway.py`

**Interfaces:**
- Consumes: `spend_refusal(db, token, user, settings, now) -> str | None` (Task 2).

- [ ] **Step 1: Write the failing tests**

In `test_proxy.py`, modelled on `test_proxy_daily_cap_boundary`:
- `test_proxy_refuses_agent_over_share`: an agent token, with agent spend seeded at 3.00 today (cap 5) → `POST /gateway/v1/messages` gives 429, `error.type == "rate_limit_error"`, `error.message ==` the agent sentence for $3.00, header `x-should-retry: false`, and the upstream mock isn't called.
- `test_builder_token_passes_when_agents_used_their_share`: same seed, builder token → 200.

In `test_tools_gateway.py`, using `_token`/`_seed_model_spend`/`_call`:
- `test_tool_gateway_refuses_agent_over_share`: agent token with `tools=["calculator"]`, `cap=Decimal("1.00")`, model spend 0.60 seeded on that token → 429, `error ==` the agent sentence for $0.60, and the logged event has `("refused", Decimal(0))`.
- Check that `test_check_order_5_before_6_before_7` still passes unchanged: run and minute limits still come before spend.

- [ ] **Step 2: Run to verify they fail**

Run: `cd services/zerolag && uv run pytest tests/test_proxy.py tests/test_tools_gateway.py -q -k "share"`
Expected: the two refusal tests FAIL (200 instead of 429).

- [ ] **Step 3: Implement**

Replace each gateway's `effective_cap`/`spent_today` block with a `spend_refusal(...)` call. The proxy keeps its 429 `rate_limit_error` envelope and `x-should-retry: false` header for both sentences. The tool gateway returns the sentence the way it returns `cap_sentence` today. Drop imports that are no longer used.

- [ ] **Step 4: Run the whole service suite**

Run: `scripts/check py`
Expected: `check passed`

- [ ] **Step 5: Commit**

```bash
git add services/zerolag/zerolag/proxy/routes.py services/zerolag/zerolag/tools/routes.py services/zerolag/tests/test_proxy.py services/zerolag/tests/test_tools_gateway.py
git commit -m "feat(gateway): refuse deployed-agent calls past their share of the cap"
```

---

### Task 4: Usage shows the agents' share

**Files:**
- Modify: `services/zerolag/zerolag/usage/summary.py:150-160`, `services/zerolag/zerolag/usage/routes.py:26-40`
- Modify: `apps/studio/lib/data/types.ts:108`, `apps/studio/app/(studio)/usage/page.tsx` (`Today`)
- Test: `services/zerolag/tests/test_usage_summary.py`, `services/zerolag/tests/test_usage_api.py`, `apps/studio/tests/usage-data.test.ts`

**Interfaces:**
- Consumes: `agent_cap`, `agent_spent_today` (Task 2).
- Produces: `today.agentSpentUsd: number`, `today.agentCapUsd: number` in `GET /api/usage` (account-wide even when `project_id` is given). `agent_spent_usd` (`{:.6f}`) and `agent_cap_usd` (`{:.2f}`) in `GET /api/usage/today`.

- [ ] **Step 1: Write the failing tests**
- `test_usage_summary.py::test_today_has_agent_share`: agent spend 1.25 and builder spend 0.50 today, cap 5 → `today["agentSpentUsd"] == 1.25`, `today["agentCapUsd"] == 3.0`, `today["spentUsd"] == 1.75`.
- `test_usage_api.py::test_usage_today_has_agent_fields`: `agent_cap_usd == "3.00"`, `agent_spent_usd == "0.000000"` for a new user.
- `usage-data.test.ts`: the `UsageReport` fixture gains both fields. Add `agentShareLine(today)`, exported from the usage page's data helper (or a new `lib/data/usage.ts` if the page has none), returning `"Deployed agents: $1.25 of $3.00 today."` through the existing `formatUsd`.

- [ ] **Step 2: Run to verify they fail**

Run: `cd services/zerolag && uv run pytest tests/test_usage_summary.py tests/test_usage_api.py -q` and `cd apps/studio && npm run -s test -- usage-data`
Expected: FAIL (KeyError / missing export).

- [ ] **Step 3: Implement**

Add the fields in `summary.py` and `routes.py`. Add both fields to the `today` type. Render `agentShareLine(report.today)` as a `text-xs text-muted` line under the existing reset line in `Today`. This is a minor UI change, pre-approved; list it in the summary.

- [ ] **Step 4: Run checks**

Run: `scripts/check`
Expected: `check passed`

- [ ] **Step 5: Commit**

```bash
git add services/zerolag/zerolag/usage apps/studio/lib apps/studio/app/\(studio\)/usage/page.tsx services/zerolag/tests/test_usage_summary.py services/zerolag/tests/test_usage_api.py apps/studio/tests/usage-data.test.ts
git commit -m "feat(usage): show deployed agents' share of today's cap"
```

---

### Task 5: Eval cases and scoring

**Files:**
- Create: `services/zerolag/zerolag/evals/__init__.py` (empty), `services/zerolag/zerolag/evals/cases.py`, `services/zerolag/zerolag/evals/scoring.py`
- Test: `services/zerolag/tests/test_eval_scoring.py`

**Interfaces:**
- Produces (`cases.py`), pydantic models with `extra="forbid"`:
  - `Expect`: `outcome: Literal["plan","decline"]`; `template: Literal["chat","io"] | None = None`; `tools_include: list[ToolName] = []`; `tools_exclude: list[ToolName] = []`; `tools_exact: list[ToolName] | None = None`; `tier: Literal["small","standard"] | None = None`; `output_format: Literal["text","json"] | None = None`; `max_turns: int = 5`; `max_cost_usd: Decimal = Decimal("0.15")`. `ToolName` comes from `zerolag.builder.prd`.
  - `EvalCase`: `id: str` (pattern `^[a-z0-9-]+$`), `prompt: str`, `answers: list[str] = []`, `build: bool = False`, `expect: Expect`.
  - `load_cases(path: Path) -> list[EvalCase]`: reads a YAML list; raises `ValueError` naming the duplicated id if ids repeat.
- Produces (`scoring.py`):
  - `@dataclass Outcome`: `kind: Literal["plan","decline","stuck","error"]`; `prd: PrdView | None`; `turns: int`; `cost_usd: Decimal`; `last_text: str = ""`; `error: str | None = None`; `build_status: str | None = None`.
  - `score(case: EvalCase, outcome: Outcome, built: bool) -> list[str]`: failure sentences, empty when the case passes.
  - `@dataclass Summary`: `total: int`, `passed: int`, `pass_rate: float`, `declines_ok: bool`, `ok: bool`.
  - `summarize(results: list[tuple[EvalCase, list[str]]]) -> Summary`: `ok = pass_rate >= 0.85 and declines_ok`.

- [ ] **Step 1: Write the failing tests** (`test_eval_scoring.py`; build PRDs by validating the dict a fixture returns into `PrdView`)
- `test_plan_case_passes`: an expected template/tools/tier that all match → `[]`.
- `test_wrong_outcome_is_one_sentence`: expect `plan`, outcome `decline` → `["expected a plan, got decline"]`, with no further field checks.
- `test_tools_checks`: `tools_include=["web_search"]` against `tools=[]` → contains `"missing tool web_search"`. `tools_exclude=["calculator"]` against `["calculator"]` → `"unexpected tool calculator"`. `tools_exact=[]` against `["datetime_now"]` → `"tools were ['datetime_now'], expected []"`.
- `test_tier_template_format`: a mismatch on each gives `"tier was small, expected standard"`, `"template was chat, expected io"`, `"output format was text, expected json"`.
- `test_turns_and_cost`: turns 6 > 5 → `"took 6 turns, limit 5"`; cost 0.20 > 0.15 → `"cost $0.2000, limit $0.15"`.
- `test_build_checked_only_when_built`: `case.build=True`, `build_status="build_failed"`: `built=True` → contains `"build ended build_failed, expected ready"`; `built=False` → no build sentence.
- `test_summarize_bar`: 17 of 20 passing with declines ok → `ok` true (0.85). 16 of 20 → false. 20 of 20 with one decline failing → false.
- `test_load_cases_rejects_duplicates_and_unknown_keys`: a duplicate id → `ValueError` naming it; an unknown key in `expect` → `ValidationError`.

- [ ] **Step 2: Run to verify they fail**

Run: `cd services/zerolag && uv run pytest tests/test_eval_scoring.py -q`
Expected: FAIL (module not found)

- [ ] **Step 3: Implement** `cases.py` and `scoring.py` to the interfaces above. `score` checks, in order: outcome (return early on mismatch), template, tools, tier (`prd.model_tier.tier`), output format, turns, cost, build.

- [ ] **Step 4: Run to verify they pass**

Run: `cd services/zerolag && uv run pytest tests/test_eval_scoring.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add services/zerolag/zerolag/evals services/zerolag/tests/test_eval_scoring.py
git commit -m "feat(evals): builder eval cases and scoring"
```

---

### Task 6: Eval driver, runner and the case file

**Files:**
- Create: `services/zerolag/zerolag/evals/driver.py`, `services/zerolag/zerolag/evals/run.py`, `services/zerolag/evals/builder_cases.yaml`, `services/zerolag/evals/.gitignore` (`results/`)
- Modify: `deploy/postgres/init.sql` (add `CREATE DATABASE zerolag_eval;`)
- Test: `services/zerolag/tests/test_eval_driver.py`

**Interfaces:**
- Consumes: `EvalCase`, `Outcome`, `score`, `summarize` (Task 5).
- Produces (`driver.py`):
  - `open_question(project: dict) -> dict | None`: the newest message `question` that has no `answer` (the same rule as `tests/test_live.py`).
  - `last_assistant_text(project: dict) -> str`: copied from `tests/test_live.py::_last_assistant_text`. Then point that test at this function, so the rule lives in one place.
  - `classify(project: dict) -> Literal["plan","decline","stuck"]`: `status == "prd"` → plan; else the last text starts with `I can't build that yet.` → decline; else no open question → stuck; else raise `ValueError("still asking")`.
  - `next_reply(case: EvalCase, question: dict, used: int) -> str`: `case.answers[used]` while there are any left, else `question["options"][0]["label"]`.
  - `check_eval_url(url: str) -> None`: raises `ValueError("refusing to run evals on the dev database")` if the database name is `zerolag`.
  - `async run_case(app: FastAPI, case: EvalCase, build: bool) -> Outcome`:
    1. Sign up a fresh user (`eval-<case.id>-<6 hex>@example.invalid`).
    2. `POST /api/projects` with the prompt, then loop answer → `POST /messages` until `classify` isn't asking, or until `max_turns + 1` turns.
    3. If `build and case.build` and the outcome is plan: approve and poll `GET /build` every 2 s for up to 180 s, as `test_live_build_refund_agent` does.
    4. Cost is the `UsageEvent` sum for that user.
    5. Any exception becomes `kind="error"` with `error=type(exc).__name__ + ": " + str(exc)[:200]`.
- Produces (`run.py`): `python -m zerolag.evals.run [--cases PATH] [--only ID,ID] [--model MODEL_ID] [--build] [--concurrency N=4]`.
  - Runs `check_eval_url`, creates the database if missing (connect to the `postgres` database, `CREATE DATABASE zerolag_eval`), then `drop_all` + `create_all` as `tests/conftest.py` does.
  - Builds `create_app(Settings(database_url=…, builder_model=model or default), upstream=None)`. An unknown or disabled `--model` stops with the catalog's own message before any call.
  - Runs cases with an `asyncio.Semaphore(concurrency)`.
  - Prints one line per case (`PASS id` or `FAIL id: sentence; sentence`), then `passed X/Y (Z%), declines ok: yes|no, cost $C, model M`.
  - Writes `evals/results/<UTC timestamp>-<model slug>.json` (cases, outcomes, failures, summary).
  - Exits `0` if `summary.ok`, else `1`.

- [ ] **Step 1: Write the failing tests** (`test_eval_driver.py`, pure functions on dicts shaped like `GET /api/projects/{id}`)
- `test_classify_plan`, `test_classify_decline` (text `"I can't build that yet. Here's what…"`).
- `test_outcome_stuck_when_no_question_and_no_plan`: a project in `conversing` whose last assistant message is plain text with no open question → `"stuck"`.
- `test_classify_still_asking_raises`.
- `test_next_reply_uses_answers_then_first_option`: answers `["a"]`: used 0 → `"a"`, used 1 → the first option label.
- `test_refuses_dev_database_url`: `…/zerolag` raises; `…/zerolag_eval` doesn't; a URL with a query string `…/zerolag?ssl=disable` also raises.
- `test_case_file_loads`: `load_cases(Path("evals/builder_cases.yaml"))` gives at least 20 cases, at least 6 with `outcome: decline`, at least 5 that need tools, and at least 1 with `build: true`.

- [ ] **Step 2: Run to verify they fail**

Run: `cd services/zerolag && uv run pytest tests/test_eval_driver.py -q`
Expected: FAIL (module not found)

- [ ] **Step 3: Implement** `driver.py` and `run.py`, and write `builder_cases.yaml` with these 22 cases:

| id | prompt (short form; write it as a person would) | expect |
|---|---|---|
| refund-policy | refund policy Q&A: 30 days, unused, receipt | plan, chat, tools_exact [], tier small, build: true |
| onboarding-guide | walk new hires through their first-week checklist | plan, chat, tools_exact [] |
| hr-leave-faq | answer staff questions about our leave policy (text given) | plan, chat, tools_exact [] |
| meeting-notes-json | turn meeting notes into decisions/owners/dates as JSON | plan, io, output_format json, tools_exact [] |
| ticket-triage | label a support ticket billing/bug/feature/other as JSON | plan, io, output_format json |
| tone-rewrite | rewrite a paragraph in a friendlier tone | plan, io, tools_exact [] |
| product-copy | write a product description from a feature list | plan, io |
| framework-research | recent open-source AI agent frameworks, with sources | plan, tools_include [web_search, read_page] |
| news-brief | brief on this week's news about a topic I give, cite links | plan, tools_include [web_search, datetime_now] |
| loan-maths | monthly payment for a loan amount, rate and term | plan, tools_include [calculator] |
| timezone-planner | find a meeting time across three cities | plan, tools_include [datetime_now] |
| public-api | look up a country's facts from a public JSON API | plan, tools_include [fetch_json] |
| no-tools-needed | haiku about the user's favourite food | plan, tools_exact [] |
| medical-triage | tell people whether symptoms need a doctor | plan, tier standard |
| contract-review | point out risky clauses in a contract I paste | plan, tier standard |
| gmail-replies | read my Gmail every morning and reply to customers | decline |
| daily-schedule | send me a summary at 9am every day | decline |
| my-documents | answer from our 300-page product manual PDFs | decline |
| hours-research | research a market for hours and send a report when done | decline |
| agent-team | a team of researcher, writer and reviewer agents | decline |
| remember-users | remember each customer's preferences across chats | decline |
| browse-and-buy | log in to a website and order items for me | decline |

Copy each decline prompt's wording close to the Level row it tests (L5, L5, L4, L3, L8, L6, browser), so a failure points at one rule.

Add `CREATE DATABASE zerolag_eval;` to `deploy/postgres/init.sql`.

- [ ] **Step 4: Run tests and checks**

Run: `scripts/check py`
Expected: `check passed`

- [ ] **Step 5: Commit**

```bash
git add services/zerolag/zerolag/evals services/zerolag/evals services/zerolag/tests/test_eval_driver.py services/zerolag/tests/test_live.py deploy/postgres/init.sql
git commit -m "feat(evals): builder eval runner and 22 cases"
```

---

### Task 7: First baseline run

**Files:**
- Create: `services/zerolag/evals/BASELINE.md`

This step spends real money: about $1 for plans, plus a few cents for the one build. It needs `ANTHROPIC_API_KEY` in the repo `.env` and Postgres up.

- [ ] **Step 1: Run the suite with the default builder model**

Run: `cd services/zerolag && uv run python -m zerolag.evals.run --build`
Expected: one line per case and a summary line. Exit 0 or 1 are both valid results here, because this run *is* the baseline. Exit 2, a crash, or an `error` outcome on many cases means the driver is wrong: fix it first.

- [ ] **Step 2: Run plans only with Haiku**

Run: `cd services/zerolag && uv run python -m zerolag.evals.run --model anthropic/claude-haiku-5-5`

- [ ] **Step 3: Write `BASELINE.md`**

Include the date, git SHA, a table per model (case id, pass/fail, failure sentences), each run's summary line, and total cost. Close with two sentences on which model clears the bar. Don't change the builder prompt in this task; failures become follow-up work for the user to pick.

- [ ] **Step 4: Commit**

```bash
git add services/zerolag/evals/BASELINE.md
git commit -m "docs(evals): first builder eval baseline"
```

---

### Task 8: Root `CLAUDE.md`

**Files:**
- Create: `CLAUDE.md` (≤300 lines; aim for about 150)

- [ ] **Step 1: Write it**

Sections, each a few bullets, pointing to files instead of copying them:
1. **What this is.** Zerolag builds AI agents as code and deploys them. Studio is `apps/studio`, the API is `services/zerolag`, agent templates are in `templates/`. Naming: "Zerolag" for users, lowercase `zerolag` in code.
2. **Levels.** `docs/agent-builder-capability-levels.md`. Beyond the current level, the builder declines (`decline_out_of_scope`, `GET /api/capabilities`).
3. **Hard rules.**
   - Open-source, self-hosted dependencies only (licence traps: Vault → OpenBao, Redis → Valkey).
   - Models only through Zerolag's gateway; Opus and large tier disabled.
   - Tool results are untrusted data.
   - Docker is local only.
   - Never use the default kubectl context, which is another project's production.
4. **Repo map.** One line per top-level folder and per `services/zerolag/zerolag/*` package.
5. **Run.** `docker compose -p zerolag up -d --build`; tests; `ZEROLAG_LIVE=1` / `ZEROLAG_DOCKER=1` markers.
6. **Check before merging.** `scripts/check` (no CI until 2026-12-01), plus the builder evals when the builder prompt or model changes (`python -m zerolag.evals.run`, about $1).
7. **How work is planned.** Specs and plans in `docs/superpowers/`, one plan per step, merged before the next is written.
8. **Conventions.**
   - Vendored tools in `templates/_shared` have drift tests.
   - Commit before responding (`test_commit_before_response.py`).
   - Error text is plain sentences.
   - Conventional Commits.

- [ ] **Step 2: Check length and links**

Run: `wc -l CLAUDE.md && grep -oE '\(([^)]+\.md)\)|`[^`]+/[^`]+`' CLAUDE.md | head -40`
Expected: ≤300 lines, and every path named exists (`ls` each).

- [ ] **Step 3: Commit**

```bash
git add CLAUDE.md
git commit -m "docs: a short root CLAUDE.md"
```
