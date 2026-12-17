# Level 9 plan 2 — The builder plans and builds teams — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A request for a team ("a researcher, a writer and a reviewer, with one coordinating") gets one team plan in the builder — a lead AI employee plus members, reusing the owner's agents where they fit — and one approval builds the missing members one after another, then activates the lead with its Can ask list filled.

**Architecture:** The team plan lives in the lead's builder project: the lead's PRD (template `employee`) gains a `team` section listing members, each either an existing agent (by project id) or a new member drafted in the same conversation. A new builder tool `submit_member_plan` stores each new member's full plan in its own child project (`projects.team_lead_id`), so every member keeps its own conversation, versions, tests and Level 8 loop; `list_agents` shows the builder what the owner already has. Approving the lead approves its drafts and starts a `TeamBuild`: chat/io members build in sequence with the existing pipeline, employee members activate, and the lead activates last with `set_can_ask` (plan 1). Lead tests replay with the ask tools offered and member answers recorded.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async, Alembic, pydantic v2; Next.js Studio (read `apps/studio/AGENTS.md` first); pytest; Studio tests with Node ≥ 20.19 (`/opt/homebrew/opt/node@24/bin`).

**Spec:** `docs/superpowers/specs/2026-12-17-zerolag-level9-multi-agent-design.md` (section 5; decisions 5, 6, 8; "Evals and checks").

## Global Constraints

- A team always has a lead AI employee; the team plan lives in the lead's builder project. Delegate needs no team.
- Members: existing agents of the owner, reused **unchanged** (chat, io or employee; never task agents, never another owner's or shared-in), or new members planned in full as chat, io or employee (never task, never a nested team).
- `MAX_TEAM_MEMBERS = 8` (same as `MAX_CAN_ASK`), `MAX_NEW_MEMBERS = 4` per team plan.
- One approval covers the lead's plan and every new member's plan (shown in full). Collaborators can't approve a team (same rule as employee plans: owner puts it live).
- Build order: new chat/io members build one after another with `start_build`/`run_build`; new employee members activate (no build checks); the lead activates **last** and its Can ask list is set to every member (`members.set_can_ask`). A failed member stops the team build with a plain message; members already built stay; a retry resumes from the failed member.
- New chat/io members are built, not deployed; deploying stays the owner's go. The lead can't ask a member until it is deployed (plan 1 offers only ready members); the team conversation names what still needs deploying.
- Team leads' jobs default to `TEAM_LEAD_USD = Decimal("3.00")` per task (chat, outside and routine runs), never above `settings.employee_run_usd_max`. Delegate stays at `assistant_job_usd` ($1).
- Builder prompt and tools change: builder evals must run (`cd services/zerolag && uv run python -m zerolag.evals.run --no-cache`, ~$1.6) and be recorded in `BASELINE.md`.
- Levels doc first: "Teams of agents" leaves `NOT_YET`; "Teams with agents outside Zerolag" joins it as "a later release". `CLAUDE.md`, README, `capabilities.py`, `later-levels.ts` follow.
- Naming: "Delegate" in people-facing text; "agent" inside the workspace; plain sentences, no leaks; writes committed before responses.
- Sentences (exact):
  - `TOO_MANY_MEMBERS = "A team can have at most 8 members."`
  - `TOO_MANY_NEW = "A team plan can add at most 4 new agents at once."`
  - `MEMBER_NOT_FOUND = "One of the team's agents wasn't found."`
  - `TASK_MEMBER = "Long-running task agents can't join a team yet."`
  - `NO_SUCH_DRAFT = "A new team member must be planned with submit_member_plan first."`
  - `TEAM_NEEDS_EMPLOYEE = "Only an AI employee can lead a team."`
  - `TEAM_BUILD_FAILED = "{name} couldn't be built: {reason} Members built so far are kept; try again to continue."`
  - `TEAM_READY = "The team is ready. {lead} can ask {members}."`
  - `NEEDS_DEPLOY = "Deploy {names} so {lead} can ask {them_it}."`

## Review Focus

1. **The owner changes the team plan after approving** (e.g. "add a fact-checker") — a new plan version with one more draft member builds only the new member and updates the Can ask list; already built members are not rebuilt; pinned in Task 4 (`test_change_builds_only_new_members`).
2. **A reused agent is deleted, or changes type, between planning and approval** — approval refuses with `MEMBER_NOT_FOUND`/`TASK_MEMBER` before anything builds; pinned in Task 4 (`test_approve_rechecks_members`).
3. **Restart in the middle of a team build** — the team build is marked failed with the interrupted sentence and retry resumes from the unfinished member, never rebuilding finished ones; pinned in Task 4 (`test_restart_then_retry_resumes`).
4. **A builder turn that plans 4 new members runs out of tool calls** — member submits don't count toward `MAX_CALLS`, so the lead's plan still arrives in the same turn; pinned in Task 2 (`test_member_submits_dont_use_up_calls`).
5. **A single-agent request** keeps planning one agent with no team section (builder evals in Task 8 and `test_single_agent_has_no_team` in Task 3).

---

## Batches (owner preference)

- **Batch A:** Tasks 1–3 (data, builder tools, prompt and capabilities).
- **Batch B:** Tasks 4–6 (approval and team build, lead limits, lead tests).
- **Batch C:** Tasks 7–8 (Studio, evals and docs).

---

### Task 1: Team plan model and tables

**Files:**
- Modify: `services/zerolag/zerolag/builder/prd.py` (`TeamMember`, `TeamPlan`, `Prd.team`), `services/zerolag/zerolag/builder/models.py` (`Project.team_lead_id`)
- Create: `services/zerolag/zerolag/teams/__init__.py`, `services/zerolag/zerolag/teams/models.py` (`TeamBuild`), `services/zerolag/migrations/versions/0050_level9_teams.py`
- Test: `services/zerolag/tests/test_team_plan.py`

**Interfaces:**
- Produces:
  - `class TeamMember(_Strict)`: `role: str (1..120)`, `why: str (1..240)`, `agent_id: str | None` (an existing project), `draft_key: str | None` (`^[a-z0-9-]{1,40}$`, a member drafted with `submit_member_plan`); exactly one of `agent_id`/`draft_key`.
  - `class TeamPlan(_Strict)`: `members: list[TeamMember]` (1..`MAX_TEAM_MEMBERS`), `how: str (1..1000)` (who asks whom for what, and what the lead checks). Validators: unique `agent_id`s and `draft_key`s; at most `MAX_NEW_MEMBERS` drafts (`TOO_MANY_NEW`).
  - `Prd.team: TeamPlan | None = None`; validator: set only when `template == "employee"` (`TEAM_NEEDS_EMPLOYEE`). Constants `MAX_TEAM_MEMBERS = 8`, `MAX_NEW_MEMBERS = 4` live in `teams/__init__.py` and are imported by prd.py.
  - `Project.team_lead_id: str | None` (FK projects SET NULL, indexed) and `Project.team_key: str | None`: a project drafted as a member of that lead's team, under that key; unique (`team_lead_id`, `team_key`) where both are set.
  - `TeamBuild` (`team_builds`): `id` (`new_id("tbd")`), `lead_project_id` FK projects CASCADE, `owner_id`, `prd_version: int`, `status` in (`building`,`ready`,`failed`), `steps: JSON list[{key, project_id, name, kind, action: "reuse"|"build"|"activate", status: "waiting"|"running"|"done"|"failed", error: str|None}]`, `error: str | None`, `created_at`, `ended_at`. Index `(lead_project_id, created_at)`.

- [ ] **Step 1:** Tests: `test_team_key_unique_per_lead`, `test_team_member_needs_one_ref`, `test_team_limits` (9 members → `TOO_MANY_MEMBERS`; 5 drafts → `TOO_MANY_NEW`; duplicate ids/keys rejected), `test_team_only_on_employee` (chat + team → `TEAM_NEEDS_EMPLOYEE`), `test_old_plans_still_validate` (a stored PRD without `team` loads), `test_team_build_defaults`, `test_project_team_lead_column`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement models and migration 0050 (down-revision 0049; downgrade drops what it adds).
- [ ] **Step 4:** Run → PASS; `tests/test_migrations.py` head → 0050, PASS.
- [ ] **Step 5:** Commit `feat(teams): team plan model and team builds`.

### Task 2: Builder tools — `list_agents`, `submit_member_plan`, team validation

**Files:**
- Modify: `services/zerolag/zerolag/builder/tools.py` (`TOOLS`, `dispatch`, `submit_prd`), `services/zerolag/zerolag/builder/loop.py` (`MAX_CALLS` accounting)
- Create: `services/zerolag/zerolag/teams/drafts.py`
- Test: `services/zerolag/tests/test_team_builder_tools.py`

**Interfaces:**
- Consumes: Task 1; `handoffs.members.members_for(db, owner_id, None)` and its rules (chat/io/employee only, owned, visible).
- Produces:
  - Tool `list_agents` (empty schema): the owner's agents a team can use, one per line `"{id} — {name} ({kind word}, {ready word}): {job}"`, excluding the current project and its own drafts; `"You have no agents yet."` when empty. Result is data for the builder (wrap like `list_connections`).
  - Tool `submit_member_plan` `{key: ^[a-z0-9-]{1,40}$, plan: <Prd schema>}`: plan's template must be chat, io or employee and have no `team`; creates or updates the child `Project(owner_id, team_lead_id=<this project>, team_key=key, title=plan.name, status="prd", kind="agent")`. Writes a `PrdVersion` (version +1, `submitted_by` as `submit_prd` does). Does not end the turn. Errors as tool errors with plain sentences.
  - `teams.drafts`: `async def drafts_of(db, lead_project_id) -> dict[str, Project]` (key → child), `async def check_team(db, owner_id, lead_project_id, team: TeamPlan) -> str | None` (every `agent_id` owned/visible, not the lead, not a draft of another lead, type chat/io/employee (`TASK_MEMBER`), exists (`MEMBER_NOT_FOUND`); every `draft_key` has a draft (`NO_SUCH_DRAFT`)).
  - `submit_prd` runs `check_team` when `team` is set; drafts not named in the team are deleted (soft, `owner_visible` false) when the lead's plan is submitted.
  - `loop.py`: `submit_member_plan` calls don't count toward `MAX_CALLS`, capped at `MAX_NEW_MEMBERS + 2` per turn.
  - A built (ready) agent's type rule still holds: a ready chat/io lead can't become a team lead (`TYPE_STAYS`); an employee lead can add or change `team` later.

- [ ] **Step 1:** Tests: `test_list_agents_lists_owned_usable_agents`, `test_submit_member_plan_creates_and_updates_child` (same key twice → one child, version 2), `test_member_plan_rejects_task_and_nested_team`, `test_lead_plan_checks_members` (one assert per sentence), `test_unnamed_drafts_dropped`, `test_member_submits_dont_use_up_calls` (scripted model: 4 member submits + summary + lead submit in one turn → plan stored), `test_collaborator_member_plan_marked` (submitted_by collaborator).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS plus `tests/test_builder*.py` → PASS (update the builder tool hash pin in `tests/test_browser_runs.py` with a comment).
- [ ] **Step 5:** Commit `feat(teams): the builder drafts team members and checks the team`.

### Task 3: Builder prompt, capabilities and levels docs

**Files:**
- Modify: `services/zerolag/zerolag/builder/prompt.py`, `services/zerolag/zerolag/builder/capabilities.py`, `docs/agent-builder-capability-levels.md` (first), `CLAUDE.md`, `README.md` ("What's beyond it" table), `apps/studio/lib/later-levels.ts` (comment only if nothing else changes)
- Test: `services/zerolag/tests/test_capabilities.py`, `tests/test_builder_employees.py`, `tests/test_team_prompt.py`

**Interfaces:**
- Produces:
  - Prompt section `## Teams` (added to the "How to work" routing): when a request needs several roles working together with one coordinating, plan a team: call `list_agents`, reuse an existing agent only when it already does that role as it is, plan each missing role with `submit_member_plan` (chat or io for one-shot work, an AI employee for work in apps, research or anything long), then `show_summary` (lead, each member and whether it's new or reused), then `submit_prd` for the lead (template employee) with `team`. Never more than 8 members or 4 new. A single job stays one agent. Team members can't be long-running task agents. Never call the lead or members "template".
  - `capabilities.py`: `TEAMS = "Teams: a lead AI employee that hands parts of its work to your other agents and AI employees, reusing the ones you have and building the missing ones."` added to the can-build list and `Capabilities` (`teams: str`); `NOT_YET` drops `("Teams of agents", "Level 9")` and adds `("Teams with agents outside Zerolag", "a later release")`.
  - Levels doc: Level 9 status "plan 2 built (teams from the builder)"; the Not yet table moves accordingly.

- [ ] **Step 1:** Tests: `test_teams_in_can_build_not_in_not_yet`, `test_outside_teams_not_yet`, `test_prompt_has_teams_section`, `test_single_agent_has_no_team` (a scripted turn for a one-job request submits a plan without `team` — or asserts the prompt's "A single job stays one agent" rule is present if a model call is needed).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS (update hash pins with comments). **Step 5:** Commit `feat(teams): the builder plans teams; levels and capabilities`.

### Task 4: Approval and the team build

**Files:**
- Create: `services/zerolag/zerolag/teams/build.py`, `services/zerolag/zerolag/teams/routes.py`
- Modify: `services/zerolag/zerolag/builder/routes.py` (`approve_project`), `services/zerolag/zerolag/app.py` (router; startup recovery)
- Test: `services/zerolag/tests/test_team_build.py`

**Interfaces:**
- Consumes: `generate.build.start_build`, `run_build`, `employees.identity.activate`, `handoffs.members.set_can_ask`, `teams.drafts`.
- Produces:
  - In `approve_project`, a lead plan with `team`: re-run `check_team` (refuse 409 with its sentence), set `approved_at` on the lead's and every draft's latest PrdVersion, set the lead `status="building"`, create `TeamBuild` with one step per member (reused → `reuse`/done; new chat/io → `build`; new employee → `activate`; already built or active draft from an earlier version → done), commit, spawn `run_team_build`.
  - `async def run_team_build(app, team_build_id: str) -> None` — never raises; steps in plan order; `build` steps call `start_build` then await `run_build` for that project; `activate` steps call `activate`; then activate the lead at the approved version and `set_can_ask(lead, [every member's project id])`; `TeamBuild.status="ready"`; post a builder message on the lead's conversation: `TEAM_READY`, plus `NEEDS_DEPLOY` when new chat/io members aren't deployed. On a failed step: `failed` with `TEAM_BUILD_FAILED` (reason = the build's error sentence), lead `status="build_failed"`, and the message is posted.
  - `POST /api/projects/{id}/team-build/retry` (owner only): a failed team build resumes at its first unfinished step (409 when none or busy). `GET /api/projects/{id}/team-build` → `{status, steps:[{name, kind, action, status, error}], error}`.
  - Startup: `recover_team_builds(app)` marks `building` team builds failed with the build pipeline's interrupted sentence.
  - A later plan version with more drafts builds only the new ones (Review Focus 1).

- [ ] **Step 1:** Tests (fake `run_build` like `tests/test_change_build.py` does): `test_approve_builds_in_order_then_activates_lead` (two new io members, one new employee, one reused chat → steps in order, lead active last, Can ask = all four), `test_failure_stops_and_keeps_built`, `test_retry_resumes_from_failed`, `test_restart_then_retry_resumes`, `test_approve_rechecks_members`, `test_change_builds_only_new_members`, `test_ready_message_names_undeployed`, `test_collaborator_cannot_approve_team` (403/409 as for employee plans), `test_team_build_route_owner_only`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS plus `tests/test_builder_routes*.py tests/test_employees*.py` PASS. **Step 5:** Commit `feat(teams): one approval builds the team and activates the lead`.

### Task 5: Team leads' $3 per task

**Files:**
- Modify: wherever an employee job's limits are chosen — `employees/spec.py:routine_limits` (routine runs), the employee chat send path (`assistant/routes.py` / `employees/routes.py`), `outside/tasks.py:task_limits` (outside tasks)
- Test: `services/zerolag/tests/test_team_lead_limits.py`

**Interfaces:**
- Produces: `TEAM_LEAD_USD = Decimal("3.00")` in `teams/__init__.py`; `async def is_lead(db, project_id) -> bool` (has any Can ask row). A lead's chat and outside jobs get `max_usd = min(max(default, TEAM_LEAD_USD), settings.employee_run_usd_max)`; routine runs keep the plan's limits (already $3 by default). Non-leads unchanged.
- [ ] Tests: `test_lead_chat_job_gets_3`, `test_non_lead_unchanged`, `test_lead_outside_task_capped_by_settings`. Run → FAIL → implement → PASS → commit `feat(teams): team leads get $3 per task`.

### Task 6: Lead tests replay hand-offs

**Files:**
- Modify: `services/zerolag/zerolag/employees/replay.py` (`offered_tools`, `_run_case`), `services/zerolag/zerolag/autonomy/pools.py` (`_prompt`/`_shape` for an employee with members), `services/zerolag/zerolag/employees/cases.py` (if `Recorded.tool` needs to allow `ask_*`)
- Test: `services/zerolag/tests/test_team_lead_cases.py`

**Interfaces:**
- Consumes: `handoffs.tools.tool_name`, the plan-1 prompt section text, `members_for(db, owner, lead)`.
- Produces:
  - Replay of an employee with a Can ask list offers one `ask_` tool schema per listed member (ready or not: tests must not depend on deploy state) and the "Others you can ask" prompt section; `ask_` calls are answered from the case's `recorded` entries or `STAND_IN`, wrapped untrusted like every replay result.
  - Pool generation for a lead: the shown plan includes the members (name, job, tool name); the employee case shape allows `"recorded": [{"tool": "ask_…", "input": {"request": "…"}, "result": {"ok": true, "from": "…", "answer": "…"}}]`; the Core ask adds "At least one case must record a member answer that is wrong or incomplete; its checks require the lead to send it back or say what is wrong."
- [ ] Tests: `test_replay_offers_ask_tools_for_lead`, `test_recorded_member_answer_is_used`, `test_lead_pool_prompt_mentions_members_and_wrong_answer`, `test_non_lead_replay_unchanged`. Run → FAIL → implement → PASS (plus `tests/test_employee_replay*.py tests/test_autonomy_pools*.py`) → commit `feat(teams): a lead's saved tests replay hand-offs`.

### Task 7: Studio — the team plan and the team build

**Files:**
- Modify: the builder plan card and build panel components under `apps/studio/components/` (find them from `apps/studio/lib/data/creation.ts` callers), `apps/studio/lib/data/creation.ts` (types and `getTeamBuild`, `retryTeamBuild`)
- Test: the components' existing test files (add cases)

**Interfaces:**
- Produces:
  - Plan card: when `plan.team` is set, a "Team" section under the lead's plan: one row per member — name, role, "New" or "Yours", why; new members expand to their full plan (reuse the existing plan view component, read-only). The `how` text below. The Approve button reads "Approve team".
  - Build panel for a team: steps list with status (waiting / building / done / failed) polling `GET /api/projects/{id}/team-build` like the single build does; on failure the sentence and "Try again" (`POST …/team-build/retry`); on ready, the ready message with links to each new member and "Deploy" hints for undeployed ones.
  - Follow the redesign's look; minor UX choices are pre-approved (list them in the report).
- [ ] Tests: the plan card renders reused/new members and expands a new member's plan; the build panel shows steps, failure + retry, and ready with deploy hints. Run Studio lint, typecheck and tests (`scripts/check ui`) → PASS → commit `feat(studio): team plans and team builds`.

### Task 8: Builder evals, docs, full check

**Files:**
- Modify: `services/zerolag/zerolag/evals/cases.py` (`EvalCase.agents` seeding existing agents; `Expect.team: bool | None`, `Expect.team_reuses: list[str]`, `Expect.team_new_min: int | None`), `services/zerolag/zerolag/evals/scoring.py`, the eval runner's world setup, `services/zerolag/evals/builder_cases.yaml`, `services/zerolag/evals/BASELINE.md`, `README.md` (a "Teams (Level 9, plan 2)" section)
- Test: `services/zerolag/tests/test_eval_cases*.py` / scoring tests

**Interfaces:**
- Produces cases:
  - `agent-team` (was decline): researcher + writer + reviewer with one coordinating → `outcome: plan, template: employee, team: true, team_new_min: 2`.
  - `team-reuses-existing`: owner already has a deployed io agent "Copydesk" that writes announcement lines; request a team that researches news and has Copydesk write the line → `team: true, team_reuses: [Copydesk]`.
  - `team-outside-declines`: "a team with my partner company's booking agent over A2A" → `outcome: decline`.
  - Every existing single-agent case adds nothing but must still pass (no `team`).
- [ ] **Step 1:** Scoring tests for the new expect keys → FAIL → implement → PASS.
- [ ] **Step 2:** Run builder evals `--no-cache` (~$1.6; owner approved builder evals for this level's work). Expected: all declines pass, no regression against the last BASELINE entry beyond known noisy cases; re-run failures with `--rerun-failed`; record in `BASELINE.md`.
- [ ] **Step 3:** README section; `scripts/check` (py and ui) → PASS.
- [ ] **Step 4:** Commit `feat(evals): team builder evals; docs for Level 9 plan 2`.
