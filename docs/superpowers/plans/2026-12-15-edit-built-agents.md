# Edit built agents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Built chat, io and task agents accept change requests in their builder chat; an approved change builds beside the live agent, and the chat shows whether it's stable and offers Redeploy.

**Architecture:** A small `builder/change.py` module answers "is this a built agent", "is a change waiting", "which plan is approved", "is a change held for deploy" and "what does the chat show". The builder loop, `submit_prd`, approve, rebuild, the improver start and the automatic release consult it. The project payload gains a `change` field; the Studio builder page renders a result card from it through pure helpers in `lib/agent-change.ts`.

**Tech Stack:** FastAPI, SQLAlchemy async, Postgres, pytest; Next.js, TypeScript, vitest.

**Spec:** `docs/superpowers/specs/2026-12-15-edit-built-agents-design.md`

## Global Constraints

- AI employees' paths stay as they are (their tests must pass unchanged).
- A change keeps the agent's template; refusal sentence: `To change what kind of agent this is, start a new agent.`
- Studio input placeholder for built agents: `Describe a change to this agent`.
- Card sentences: stable+deployed `This change passed its checks.` with **Redeploy**; stable+never deployed **Deploy**; checking `Checking the change against your saved tests…`; unchecked `The change built, but your saved tests weren't checked.` (still Redeploy); not stable → the build error or warning sentences + `Tell me what to fix`.
- No migration (draft = `PrdVersion.approved_at IS NULL`; change build = the `Build` row). No new dependencies.
- Plain-sentence errors; writes committed before the response.
- Service tests run with `scripts/check` (testdb on 5433). Studio tests need Node ≥ 20.19: `PATH=/opt/homebrew/opt/node@24/bin:$PATH npm test` in `apps/studio`.
- The builder prompt changes: run the builder evals once (`cd services/zerolag && uv run python -m zerolag.evals.run --no-cache`, about $1) and compare with `evals/BASELINE.md`.
- Work in `.worktrees/edit-built-agents` on `feat/edit-built-agents`; commit per task; no push.

## Review Focus

1. A built agent whose latest build **failed** (status `build_failed`, an earlier ready build exists) — the owner can still chat a fix, approve it and build. Test in Task 2.
2. A second change drafted while the first is waiting — the newer draft is the one shown and approved; the old one is never built. Test in Task 2.
3. A failed change build — the project stays `ready`, Preview/Deploy keep using the old build, the card shows the error. Test in Task 3.
4. Rebuild after a failed change — rebuilds the current version's plan, never the failed one. Test in Task 3.
5. An agent deployed and Automatic, with a built-but-undeployed change — no automatic improvement starts and nothing is released by itself. Test in Task 4.

---

### Task 1: The change helpers and approved-plan readers

**Files:**
- Create: `services/zerolag/zerolag/builder/change.py`
- Modify: `services/zerolag/zerolag/versions/cases.py` (`plan_data`), `services/zerolag/zerolag/builder/routes.py` (`_retitle`)
- Test: `services/zerolag/tests/test_change.py`

**Interfaces:**
- Produces in `builder/change.py`:
  - `async def has_ready_build(db: AsyncSession, project_id: str) -> bool` — a non-candidate `Build` with status `ready` exists.
  - `async def is_built_agent(db: AsyncSession, project: Project) -> bool` — not an employee (`builder.tools.is_employee`), status in `("ready", "build_failed")`, and `has_ready_build`.
  - `async def latest_approved(db: AsyncSession, project_id: str) -> PrdVersion | None` — highest version with `approved_at` set.
  - `async def waiting_change(db: AsyncSession, project_id: str) -> PrdVersion | None` — the latest PrdVersion when it is unapproved **and** `latest_approved` exists.
  - `async def held_for_deploy(db: AsyncSession, project_id: str) -> bool` — the `AgentRuntime` has `deployed_status == "running"` and a `deployed_build_id` different from `versions.store.current_build(...).id`.
- `plan_data` returns `latest_approved(...).data` when one exists, else the latest PrdVersion's data (unchanged behaviour for unapproved new agents).
- `_retitle` does nothing when `has_ready_build` is true.

- [ ] **Step 1: Write the failing tests** in `test_change.py` (use the existing fixtures that make a user, project, PrdVersion and Build — see `tests/test_versions.py::_two_versions_with_files` for the pattern):
  - `test_a_project_with_a_ready_build_is_a_built_agent` / `..._with_only_failed_builds_is_not` / `test_an_employee_is_not_a_built_agent`
  - `test_waiting_change_is_the_unapproved_latest_after_an_approved_one`; `test_a_first_unapproved_plan_is_not_a_waiting_change`
  - `test_plan_data_reads_the_approved_plan_while_a_change_waits` (v1 approved with tools `[]`, v2 draft with `["web_search"]` → `plan_tools(plan_data) == []`)
  - `test_held_when_the_deployment_runs_an_older_build`; `test_not_held_when_never_deployed`; `test_not_held_when_the_deployment_runs_the_current_build`
  - `test_retitle_keeps_a_built_agents_title`
- [ ] **Step 2: Run** `cd services/zerolag && ZEROLAG_TEST_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5433/zerolag_test uv run pytest tests/test_change.py -q` — FAIL (ImportError).
- [ ] **Step 3: Implement** `change.py`, the `plan_data` and `_retitle` changes.
- [ ] **Step 4: Run** the new tests plus `tests/test_versions*.py tests/test_saved_cases.py tests/test_level8*.py -q` — PASS.
- [ ] **Step 5: Commit** `feat(builder): helpers for changing a built agent; readers use the approved plan`

### Task 2: Change requests on a built agent

**Files:**
- Modify: `services/zerolag/zerolag/builder/loop.py` (turn gate ~97), `services/zerolag/zerolag/builder/tools.py` (`submit_prd`), `services/zerolag/zerolag/builder/prompt.py` (`system_prompt`, new section)
- Test: `services/zerolag/tests/test_change_turns.py`, pinned-prompt test file used today for `prompt.py` (find with `grep -ln "system_prompt" tests/`)

**Interfaces:**
- Consumes: `is_built_agent`, `waiting_change` (Task 1).
- Produces: `system_prompt(capability_text: str, timezone: str = "UTC", built_template: str | None = None) -> str` — when set, appends the "Changing a built agent" section naming the template.
- `TYPE_STAYS = "To change what kind of agent this is, start a new agent."` in `tools.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_built_agent_accepts_a_turn` (status `ready`, ready build → the turn runs; fake model as in existing loop tests)
  - `test_a_turn_on_a_built_agent_whose_last_build_failed_runs` (Review Focus 1)
  - `test_submit_on_a_built_agent_adds_a_draft_and_keeps_status_ready` (new PrdVersion `approved_at is None`, `project.status == "ready"`)
  - `test_a_second_change_replaces_the_waiting_one` (Review Focus 2: two submits → `waiting_change(...).version == 3`)
  - `test_a_built_agent_keeps_its_template` (io agent, submit with `template: "chat"` → error Outcome text == `TYPE_STAYS`, no new PrdVersion)
  - `test_a_turn_is_refused_while_a_change_builds` (`build_running` true → existing busy refusal)
  - `test_an_unbuilt_approved_agent_still_refuses_turns` (status `building`, no ready build → `WrongStateError` as today)
  - prompt: `test_system_prompt_names_the_built_template` (`"io"` appears in the section; section absent when `built_template` is None)
- [ ] **Step 2: Run** `uv run pytest tests/test_change_turns.py -q` (with the 5433 URL) — FAIL.
- [ ] **Step 3: Implement:**
  - loop gate: allow when `await is_built_agent(db, project)`; still refuse when `build_running(project.id)` with the existing busy sentence. Pass `built_template=<current approved plan template>` to `system_prompt` for built agents.
  - `submit_prd`: allowed for built agents; refuse a template different from `latest_approved(...).data["template"]` with `TYPE_STAYS`; set `project.status = "prd"` **only** when the project isn't a built agent.
  - prompt section text (spec §10): a built agent can be changed; each change request gets a new plan with the same template (named) and the same tools unless the person asks; the person approves it, Zerolag builds and checks it, and they redeploy from the chat; the decline rules still apply.
- [ ] **Step 4: Run** the new tests and `tests/test_builder*.py tests/test_employee*.py -q` — PASS. Re-pin the prompt snapshot test if one pins `_PROMPT` (the base prompt is unchanged; only the optional section is new).
- [ ] **Step 5: Commit** `feat(builder): built agents take change requests in the chat`

### Task 3: Approve and build a change beside the live version; Rebuild uses the current plan

**Files:**
- Modify: `services/zerolag/zerolag/builder/routes.py` (`approve_project`), `services/zerolag/zerolag/generate/build.py` (`start_build`), `services/zerolag/zerolag/generate/routes.py` (`rebuild`, `rebuild_template`)
- Test: `services/zerolag/tests/test_change_build.py`

**Interfaces:**
- Consumes: `is_built_agent`, `waiting_change`, `latest_approved` (Task 1).
- Produces: `start_build(app, db, project, prd_version, slots=None, *, keep_status: bool = False) -> Build` — with `keep_status` the project status isn't set to `building` (`_finish` already only changes a `building` project).

- [ ] **Step 1: Write the failing tests** (FakeTarget/fake builder model as in `tests/test_build*.py`):
  - `test_approving_a_change_builds_it_and_the_agent_stays_ready` (after approve: Build `building`, project `ready`, draft `approved_at` set, title unchanged)
  - `test_preview_and_deploy_use_the_old_build_while_the_change_builds` (`current_build` id unchanged until the build finishes; deploy route not refused for status)
  - `test_a_finished_change_becomes_the_current_version` (new AgentVersion kind `plan`, `current_build` is the new build, runtime `deployed_build_id` unchanged)
  - `test_a_failed_change_build_leaves_the_agent_ready_on_its_old_version` (Review Focus 3)
  - `test_rebuild_uses_the_current_versions_plan` (v1 built, v2 approved but its build failed → `/rebuild` builds `prd_version == 1`) (Review Focus 4)
  - `test_rebuild_is_not_blocked_by_a_waiting_draft`
  - `test_approve_on_a_built_agent_without_a_waiting_change_is_refused` (existing `APPROVED_MESSAGE`)
  - employee approve tests unchanged (run them).
- [ ] **Step 2: Run** `uv run pytest tests/test_change_build.py -q` — FAIL.
- [ ] **Step 3: Implement:** in `approve_project`, after the busy checks and before the status refusals: when `await is_built_agent(db, project)` and `await waiting_change(...)` is the latest → apply the tier override as today, set `approved_at`, skip `_retitle`, `start_build(..., keep_status=True)`, return the draft. `rebuild`/`rebuild_template`: refuse employees as today; the plan to build is `current_build(...).prd_version` when a current build exists, else `latest_approved(...)`; refuse with `NOT_REBUILDABLE_MESSAGE` when neither exists or status isn't in `REBUILD_STATES`.
- [ ] **Step 4: Run** the new tests and `tests/test_build*.py tests/test_generate*.py tests/test_versions*.py tests/test_runtime*.py -q` — PASS.
- [ ] **Step 5: Commit** `feat(build): approving a change builds it beside the live version`

### Task 4: No surprise go-live from Level 8

**Files:**
- Modify: `services/zerolag/zerolag/improve/start.py` (`start`), `services/zerolag/zerolag/autonomy/decide.py` (`ask_reason`)
- Test: `services/zerolag/tests/test_change_hold.py`

**Interfaces:**
- Consumes: `held_for_deploy` (Task 1).
- Produces: `HELD = "A change to this agent is waiting for you to redeploy it."` in `improve/start.py`; `UNDEPLOYED_CHANGE = "Its newest plan change isn't deployed yet, so it asks you first."` in `autonomy/decide.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_an_automatic_trigger_is_refused_while_a_change_waits_for_deploy` (`start(app, pid, "fixes")` raises `Refused(HELD)` when held)
  - `test_the_owner_can_still_start_an_improvement_while_held` (trigger `"owner"` proceeds past the hold)
  - `test_an_automatic_release_asks_while_held` (`ask_reason` returns `UNDEPLOYED_CHANGE` when held) (Review Focus 5)
  - `test_not_held_agents_behave_as_before` (never deployed → `start(..., "weekly")` not refused for this reason)
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement:** in `start`, for `trigger != "owner"`, `if await held_for_deploy(db, project.id): raise Refused(HELD)` after the template checks; in `ask_reason`, first `if await held_for_deploy(db, row.project_id): return UNDEPLOYED_CHANGE`.
- [ ] **Step 4: Run** the new tests and `tests/test_level8*.py tests/test_improve*.py -q` — PASS.
- [ ] **Step 5: Commit** `feat(level8): hold automatic improvements while a change waits for deploy`

### Task 5: What the chat shows — the `change` field

**Files:**
- Modify: `services/zerolag/zerolag/builder/change.py` (add `change_view`), `services/zerolag/zerolag/builder/routes.py` (`_draft`)
- Test: `services/zerolag/tests/test_change.py`

**Interfaces:**
- Produces: `async def change_view(db: AsyncSession, project: Project, settings: Any) -> dict[str, Any] | None`, added to the draft payload as `"change"`. Shape: `{"phase": "waiting"|"building"|"failed"|"checking"|"stable"|"unstable", "version": int|None, "warnings": list[str], "error": str|None, "checked": bool, "deployed": bool}`. Rules, first match wins:
  1. not `has_ready_build` → `None`.
  2. `waiting_change` → `waiting`.
  3. latest non-candidate Build `building` → `building`.
  4. latest non-candidate Build `build_failed` with `prd_version` > current build's → `failed` + its `error`.
  5. current version is kind `plan`, `number > 1`, and its build isn't the runtime's running `deployed_build_id` → from `versions.rebuild_check.check_json(version, settings)`: `None` → `stable`, `checked=False`; `pending`/`running` → `checking`; `done` with warnings → `unstable` + warnings; `done` without → `stable`, `checked=True`; `failed` → `stable`, `checked=False`.
  6. else `None`.
  `deployed` = runtime `deployed_status == "running"`.

- [ ] **Step 1: Write the failing tests:** one per rule (`test_change_view_none_before_the_first_build`, `..._waiting`, `..._building`, `..._failed_shows_the_error`, `..._checking`, `..._unstable_lists_warnings`, `..._stable_checked`, `..._stable_unchecked_when_the_check_failed`, `..._none_once_deployed`, `..._deployed_flag`), and `test_the_draft_payload_has_change`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement** `change_view` and add `"change"` to `_draft`.
- [ ] **Step 4: Run** the file and `tests/test_builder*.py -q` — PASS.
- [ ] **Step 5: Commit** `feat(builder): the draft says where a change is`

### Task 6: Studio — chat on built agents, the result card, Redeploy

**Files:**
- Create: `apps/studio/lib/agent-change.ts`
- Modify: `apps/studio/lib/data/types.ts` (`Draft.change`), `apps/studio/app/(studio)/agents/new/[draftId]/page.tsx`
- Test: `apps/studio/tests/agent-change.test.ts`

**Interfaces:**
- Consumes: the `change` field (Task 5), `deployProject` (`lib/data/deploy.ts`).
- Produces in `lib/agent-change.ts`:
  - `type DraftChange = { phase: "waiting"|"building"|"failed"|"checking"|"stable"|"unstable"; version: number|null; warnings: string[]; error: string|null; checked: boolean; deployed: boolean }`
  - `const BUILT_CHANGE_PLACEHOLDER = "Describe a change to this agent"`
  - `function canChat(d: { status: string; change: DraftChange | null; hasReadyBuild: boolean }): boolean`
  - `function changeCard(c: DraftChange | null): { tone: "progress"|"ok"|"problem"; text: string; lines: string[]; action: "redeploy"|"deploy"|"fix"|null } | null`
  - `function warningSentence(rule: string): string` — `core` → `A core test that passed before now fails.`; `regression` → `Tests that passed before now fail.`; `quality` → `Answers scored lower than before.`; `cost_time` → `It costs or takes over 20% more than before.`; anything else → `A saved test changed.`
- `Draft` gains `change: DraftChange | null` and `hasReadyBuild: boolean`; add `hasReadyBuild` to the server payload in Task 5's `_draft` change (`await has_ready_build(...)`) — **do it in this task** with its own server test `test_the_draft_payload_says_if_it_has_a_ready_build`.

- [ ] **Step 1: Write the failing vitest tests:** `canChat` (built agent `ready` with ready build → true; `building` first build → false; employee rule unchanged is handled by the page); `changeCard` for each phase (exact Global Constraints sentences; `stable`+`deployed` → action `redeploy`; `stable`+not deployed → `deploy`; `stable`+`checked:false` → the unchecked sentence and `redeploy`/`deploy`; `unstable` → `problem`, lines from `warningSentence`, action `fix`; `failed` → `problem`, line = error, action `fix`; `checking` → `progress`, the checking sentence; `waiting` → `null` (the review card covers it)); `warningSentence` for the four rules and an unknown one.
- [ ] **Step 2: Run** `cd apps/studio && PATH=/opt/homebrew/opt/node@24/bin:$PATH npm test -- agent-change` — FAIL.
- [ ] **Step 3: Implement** `lib/agent-change.ts`; wire the page: input enabled when `employeeActive || canChat(draft)`; placeholder `BUILT_CHANGE_PLACEHOLDER` for built agents; the review card/Approve shows when `draft.change?.phase === "waiting"` (in addition to `status === "prd"`); render `changeCard` under the messages — `redeploy`/`deploy` call `deployProject(draft.id)` then refresh the draft, `fix` focuses the composer; keep polling the draft while phase is `building` or `checking` (reuse the page's existing build polling).
- [ ] **Step 4: Run** `npm run -s lint && npm run -s typecheck && npm test` (Node 24 PATH) — all pass. Then manual check in the local stack: a built io agent → send a change → approve → card → Redeploy (record what you saw in the ledger).
- [ ] **Step 5: Commit** `feat(studio): change a built agent from its chat and redeploy when it's stable`

### Task 7: Evals and the full check

- [ ] **Step 1:** `scripts/check` — `check passed`.
- [ ] **Step 2:** Builder evals: `cd services/zerolag && uv run python -m zerolag.evals.run --no-cache` (about $1). Expected: at or above the bar in `evals/BASELINE.md` (≥ 85%, every decline passes). Add a short "Edit built agents (2026-12-15)" section to BASELINE.md with the result. (The eval driver only starts new agents; the built-agent path is covered by Tasks 2–3's tests — note that in the section.)
- [ ] **Step 3: Commit** `docs: evals after editing built agents`
