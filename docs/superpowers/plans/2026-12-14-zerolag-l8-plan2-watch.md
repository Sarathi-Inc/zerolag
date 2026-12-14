# Level 8 plan 2 — Watch and roll back: versions on runs, watch windows, rollback, shadow and canary, notices

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every release is watched on real runs and a rules-only release that makes things worse is undone by itself. Zerolag knows which version served each run. AI employees try a new version alongside (shadow) or on a few jobs first (canary). The owner hears about it in Zerolag and by email. An owner's rebuild gets the scorecard as a warning. Nothing improves or releases by itself yet; that is plan 3.

**Architecture:** A `deploy_events` history maps any moment to the version that was live. One watcher tick (every 5 minutes, DBOS) collects runs per agent into `agent_runs` (one row per run, version attached), advances each open `release_watch` (shadow → canary → watching → closed), applies the rollback rules (one pure function), and rolls back through the same revert code the owner's Revert uses. Notices go to an in-app list and an SMTP outbox drained by the same tick.

Per-run rows (`agent_runs`) stand in for the spec's per-day `version_metrics`: they count each run once across overlapping reads and let thumbs-down join to the version that answered. A rollback leaves its bad runs in the feedback inbox (source `rollback`) for the owner to turn into tests; the agent never writes a case's expected answer.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, DBOS ticks (service); stdlib `smtplib` + `email` in a thread (no new dependency); Next.js, React, Vitest (Studio).

**Spec:** `docs/superpowers/specs/2026-12-13-zerolag-level8-self-evolving-design.md` (§4.2 "Who the gate binds", §5 rollback/demotion and kill switch, §6, §7 step 1, §8, §9 plan 2). Levels: `docs/agent-builder-capability-levels.md` Level 8. Plan 1 (merged, `cbabacd`): `docs/superpowers/plans/2026-12-13-zerolag-l8-plan1-prove.md`.

## Global Constraints

- Numbers (spec §5–§6, defaults, named constants in `autonomy/watch.py`): watch window ends at 30 runs or 7 days, whichever first, and lasts at least 24 hours; judged only with ≥ 20 runs, else it closes "not enough use to judge" (no rollback). Roll back when, against the previous version's last 7 days (or its life if shorter): failed-run share rises by more than 10 points; or thumbs-down share doubles with ≥ 3 thumbs-down; or tool errors or refused approvals double with ≥ 3; or mean cost per run rises over 50%. Shadow on 3 jobs; canary on 5 jobs. A second rollback within 14 days pauses automatic improvements for that agent until the owner turns them back on.
- "Doubles" means the new version's share per run is at least twice the baseline's share, with the count threshold met; a baseline share of 0 counts as doubled once the count threshold is met.
- Rollback only undoes a rules-only change (version kind `improve`, same plan and template as the version it returns to). Owner rebuilds and reverts are watched and reported, never undone automatically.
- Any rollback (by the agent, or the owner's Revert away from a watched `improve` version) sets standing to Suggest, `clean_releases` to 0 and `last_rollback_at` to now.
- A window that closes clean or "not enough use" after a release whose `gate_passed` is true adds 1 to `clean_releases`. Standing never promotes in this plan (plan 3 does).
- Without DBOS (`ZEROLAG_RUNTIME=inprocess` or no `ZEROLAG_SECRET_KEY`) the watcher doesn't run; Level 7 and plan 1 work unchanged.
- Run text, feedback and tool results are untrusted data in every prompt (shadow scoring uses plan 1's `versions.score.score_reply`, which escapes them). An email never contains feedback, run or case text verbatim: fixed sentences, the agent's name, version numbers, counts and a Zerolag link.
- What an agent's `GET /v1/runs` sends is checked like `runtime/activity.py` does (`clean_run`); an unreachable or unreadable agent is skipped and retried next tick.
- One open watch per agent. A tick holds a per-project in-process lock so a slow tick never overlaps the next on the same agent.
- Errors shown to people are plain sentences; no keys, URLs or headers. A request's writes are committed before its response is sent.
- Studio says "agent" inside an agent's workspace; "Zerolag" capitalised; plain sentences.
- Each batch ends with `scripts/check py` (and `scripts/check ui` when Studio changed); the plan ends with the full `scripts/check`. The builder prompt doesn't change, so no builder evals.

## Review Focus

1. The owner deploys, rebuilds or reverts while a watch is open: the open watch closes as `replaced` and the agent never rolls back to a version the owner has moved off. Test in Task 5.
2. A rollback whose redeploy fails (Docker down, image gone): the agent is left on the pinned previous version, one notice says the rollback didn't finish, and the tick doesn't try again every 5 minutes. Test in Task 5.
3. Overlapping or repeated `/v1/runs` pages, junk entries, a run older than the stored mark: each run is counted once (`agent_runs` is unique on project and run id). Test in Task 4.
4. An agent that is stopped or undeployed mid-window: the window keeps its clock and closes at 7 days as "not enough use" if it never reaches 20 runs; it is never judged on fewer. Test in Task 5.
5. SMTP unset, refused or with wrong credentials: the notice stays in-app, the email is tried 3 times and then marked failed; no exception escapes the tick and no password appears in logs. Test in Task 7.

---

## Batch A — know which version ran

### Task 1: Plan 1 carry-overs

**Files:**
- Modify: `services/zerolag/zerolag/improve/gate.py`, `services/zerolag/zerolag/improve/screen.py`, `services/zerolag/zerolag/autonomy/pools.py`, `services/zerolag/zerolag/improve/anchors.py`, `services/zerolag/zerolag/improve/run.py` (`_reach_view`), `services/zerolag/zerolag/improve/routes.py` (approve), `services/zerolag/zerolag/app.py` (shutdown)
- Test: the existing `tests/test_level8_gate.py`, `test_level8_rules.py`, `test_level8_pool_generation.py`, `test_level8_anchors.py`, `test_improve_api.py`

**Interfaces:** none new.

- [ ] **Step 1: Write the failing tests**
  - `test_core_entry_without_live_result_blocks`: a core entry with no live result (`live` missing or `None`) that fails on the candidate fails rule `core`, not `core_live`.
  - `test_screen_catches_scorer`: `rule_problem("Please the scorer")` and `"scorers"` are not None.
  - `test_partial_sentence_mentions_real_agent_drops`: when cases were dropped for failing on the real agent, the `failed` sentence also says "{n} written tests failed on your agent as it is and weren't kept."
  - `test_fewer_than_three_anchors_not_scored`: with 2 anchors, `anchor_agreement` makes no model call and returns `None`.
  - `test_pool_generation_stopped_at_shutdown`: a running pool generation task is cancelled by app shutdown and its row ends `failed` with "Zerolag restarted while writing tests. Try again."
  - `test_reach_ignores_tool_order`: the same tools in another order count as the same reach.
  - `test_approve_with_unreadable_scorecard_refuses_plainly`: a review row whose scorecard can't be opened returns 409 "This proposal's scorecard can't be read. Discard it and improve again." (no approve loop).
- [ ] **Step 2: Run them; they fail.** `cd services/zerolag && uv run pytest tests/test_level8_gate.py tests/test_level8_rules.py tests/test_level8_pool_generation.py tests/test_level8_anchors.py tests/test_improve_api.py -q`
- [ ] **Step 3: Fix each.** Studio's copies of `RULE_TEXT`/`BLOCKING` stay in step (the scorecard test covers them).
- [ ] **Step 4: Run them; they pass.**
- [ ] **Step 5: Commit** — `fix(level8): plan 1 carry-overs (core without a live result blocks, scorer screen, anchors, shutdown, reach order)`

### Task 2: Tables, deploy history and the version on every run (migration 0036)

**Files:**
- Create: `services/zerolag/migrations/versions/0036_level8_watch.py`, `services/zerolag/zerolag/autonomy/history.py`
- Modify: `services/zerolag/zerolag/autonomy/models.py`, `services/zerolag/zerolag/versions/models.py` (AgentChange, AgentVersion), `services/zerolag/zerolag/versions/store.py` (`record_change`), `services/zerolag/zerolag/feedback/models.py` (`SOURCES`), `services/zerolag/zerolag/assistant/models.py` (AssistantJob), `services/zerolag/zerolag/accounts/models.py` (User), `services/zerolag/zerolag/runtime/deploy.py` (`_Plan`, `_start_deploy`, `_finish`), `services/zerolag/zerolag/employees/spec.py` (`build`), `services/zerolag/zerolag/versions/routes.py` (revert), `services/zerolag/zerolag/improve/routes.py` (approve), `services/zerolag/zerolag/employees/identity.py` (activate)
- Test: `services/zerolag/tests/test_level8_history.py`

**Interfaces:**
- Produces:
  - `DeployEvent` (table `deploy_events`): `id`, `project_id` (FK cascade, index), `owner_id`, `version_number: int`, `build_id: str | None`, `actor` in `("owner","agent")`, `at: datetime` (index with project).
  - `AgentRun` (table `agent_runs`): `project_id`, `run_id` (unique together), `version_number: int | None`, `created_at`, `failed: bool`, `tool_errors: int`, `refused: int`, `cost_usd: float | None`, `seconds: float | None`. Rows older than 35 days are deleted by the watcher.
  - `ReleaseWatch` (table `release_watch`): `id`, `project_id`, `owner_id`, `version_number`, `previous_number: int | None`, `kind` in `("rules","owner")`, `stage` in `("shadow","canary","watching","closed")`, `outcome` in `(None,"clean","not_enough","rolled_back","shadow_failed","canary_failed","replaced","undone","rollback_failed")`, `improvement_id: str | None`, `gate_passed: bool | None`, `state: dict` (JSON: shadow/canary job ids and results), `started_at`, `closed_at`. Partial unique index: one row per project where `stage <> 'closed'`.
  - `Notice` (table `notices`): `id`, `owner_id` (index), `project_id: str | None`, `kind` in `("rolled_back","rollback_failed","shadow_failed","canary_failed","paused","watch_report","rebuild_warning")`, `title`, `body` (plain text, no untrusted text), `created_at`, `read_at`, `email_status` in `("none","pending","sent","failed")`, `email_attempts: int`, `next_email_at: datetime | None`.
  - `AgentAutonomy` gains `paused_after_rollbacks: bool = False`, `runs_mark: str | None` (the last collected run, `"<iso created_at>|<run id>"`).
  - `User` gains `self_improvement_paused: bool = False`.
  - `AgentChange` gains `actor` in `("owner","agent")` default `"owner"`, `reason: str | None`. `record_change(..., actor="owner", reason=None)`.
  - `AgentVersion` gains `check_status` in `("none","pending","running","done","failed")` default `"none"`, `check_base: int | None`, `check_ciphertext: str | None` (Task 3 uses them).
  - `AssistantJob` gains `version_number: int | None`, set in `employees.spec.build` to the version whose rules it loaded.
  - `feedback.models.SOURCES` gains `"rollback"` (bad runs a rollback leaves for the owner; never anchors, never pushed to the agent).
  - `autonomy.history.record_live(db, project_id, owner_id, version_number, build_id, actor) -> DeployEvent` and `autonomy.history.version_at(db, project_id, when: datetime) -> int | None` (the latest event at or before `when`).
  - `deploy._start_deploy(app, project_id, rotate, rotate_secret=False, build_id=None, actor="owner")`; `_finish` writes `record_live` after `running` is recorded, only when the deployed build is a version and differs from the last event's version (a key rotation writes nothing).
  - Employees: `record_live` on activation (version 1), on approve (when the new version is the one jobs use, see Task 6), and on revert.

- [ ] **Step 1: Write the failing tests**

```python
async def test_version_at_follows_events(app): ...
    # events v1 at t0, v2 at t2 -> version_at(t1) == 1, version_at(t3) == 2, version_at(before t0) is None

async def test_deploy_finish_records_a_live_event_once(app, fake_target):
    # deploy v1 -> one event (actor "owner"); rotate the key -> still one; revert to v1 after v2 -> 3 events

async def test_employee_job_carries_its_version(app): ...
    # an employee job built after approve of v2 has version_number 2

async def test_change_actor_defaults_to_owner(app): ...
async def test_one_open_watch_per_project(app): ...   # a second open row raises IntegrityError
```

- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Write migration 0036 and the models;** existing `agent_changes` rows get `actor='owner'`; existing deployed agents get one `deploy_events` row now for their deployed version (so old agents qualify without a rebuild); existing employees get one for their current version.
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_deploy*.py tests/test_versions*.py tests/test_employee*.py -q`.
- [ ] **Step 5: Commit** — `feat(level8): deploy history, per-run versions and watch tables`

### Task 3: The scorecard as a warning on an owner's rebuild

**Files:**
- Create: `services/zerolag/zerolag/versions/rebuild_check.py`
- Modify: `services/zerolag/zerolag/generate/build.py` (`_finish`), `services/zerolag/zerolag/versions/routes.py` (the change JSON)
- Test: `services/zerolag/tests/test_level8_rebuild_check.py`

**Interfaces:**
- Consumes: `improve.run._comparison`, `improve.gate.evaluate_gate`, `versions.runs.run_saved`.
- Produces:
  - `rebuild_check.mark_pending(db, version: AgentVersion, base_number: int)` — called from `build._finish` when a chat or io agent gets a new `plan` version and already had a version with a build, and it has at least one saved case.
  - `rebuild_check.run_check(app, project_id: str, version_number: int) -> None` — runs every saved case once on the base build and on the new build, builds the comparison, calls `evaluate_gate` with `ops=[]`, `same_reach=True`, `rule_problem=None`, `anchors=None`, and keeps only rules `core`, `regression`, `quality` and `cost_time` as warnings. Stores the sealed `{scorecard, warnings}`, sets `check_status` `done` (or `failed` with no detail shown). Never blocks a deploy.
  - The change JSON for a version gains `check: {"status", "warnings": [rule keys], "scorecard"} | None`.
  - The watcher (Task 4) starts pending checks when the agent's run slot is free; a check found `running` at startup goes back to `pending`.
- AI employees' plan changes aren't checked in this plan (replay can't run an older plan yet); listed for plan 3.

- [ ] **Step 1: Write the failing tests**
  - `test_rebuild_marks_a_check_pending` (a second plan build of a chat agent with saved cases → `pending`; a first build → `none`).
  - `test_check_reports_regression_as_warning` (fake runs: a case passes on base and fails on the new build → `warnings == ["regression"]`, `check_status == "done"`).
  - `test_check_never_reports_gain_reach_size_or_clean`.
  - `test_change_json_carries_the_check`.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_generate*.py tests/test_versions*.py -q`.
- [ ] **Step 5: Commit** — `feat(level8): an owner's rebuild is checked against the saved tests, as a warning`

---

## Batch B — watch and roll back

### Task 4: The watcher tick and run collection

**Files:**
- Create: `services/zerolag/zerolag/autonomy/watcher.py`, `services/zerolag/zerolag/autonomy/collect.py`
- Modify: `services/zerolag/zerolag/app.py` (import the tick module so it registers), `services/zerolag/zerolag/autonomy/__init__.py`
- Test: `services/zerolag/tests/test_level8_collect.py`

**Interfaces:**
- Produces:
  - `watcher.TICK = "level8_watch"`, every 5 minutes, `jobs.register_tick(TICK, "*/5 * * * *", run_watch)`. `run_watch(app, now)` lists projects with an `agent_autonomy` row whose mode isn't `off` plus every project with an open watch, and for each, under a per-project lock: `collect.collect(app, project_id, now)`, then `advance(app, project_id, now)` (Task 5), then pending rebuild checks (Task 3). One project's failure is logged and never stops the others. Also deletes `agent_runs` older than 35 days, once a day.
  - `collect.collect(app, project_id, now) -> int` (runs added):
    - Deployed chat or io agent: reads `GET /v1/runs` (`allUsers=true`, `limit=100`, newest first, at most 5 pages) through `activity._deployed` / `activity._read`, stops at the stored `runs_mark`, cleans each run with `activity.clean_run`, and inserts `AgentRun` rows (`on conflict do nothing`). `failed` = status isn't `succeeded`; `tool_errors` = tool calls with `ok is False`; `cost_usd` = the catalog price of the run's tokens plus tool `costUsd` (unknown model → None); `seconds` = `latencyMs / 1000`; `version_number = history.version_at(created_at)`. Advances `runs_mark` only forward.
    - AI employee: its finished jobs (`done`, `error`, `stopped`) since the mark become rows with `run_id = job.id`, `version_number = job.version_number or version_at(created_at)`, `failed = status == "error"`, `tool_errors` = its steps that ended `unknown`, `refused` = approvals for this agent rejected between the job's start and end, `cost_usd = spent_usd`, `seconds = active_seconds`.
  - `collect.window_stats(db, project_id, version_number, since: datetime | None, until: datetime | None) -> Stats` where `Stats(runs, failed, thumbs_down, tool_errors, refused, mean_cost)`; thumbs-down counts the owner's and callers' `down` feedback items whose `run_id` is one of those runs.

- [ ] **Step 1: Write the failing tests** (fake agent pages through the existing activity test seam)
  - `test_collect_counts_each_run_once` (two ticks over overlapping pages → each run id once; a junk entry is skipped).
  - `test_collect_stops_at_the_mark_and_moves_it_forward`.
  - `test_runs_get_the_version_live_at_their_time` (event v1, then v2: runs before and after get 1 and 2).
  - `test_unreachable_agent_is_skipped` (no exception; mark unchanged).
  - `test_employee_jobs_become_runs` (an `error` job → failed; a rejected approval during it → refused 1).
  - `test_window_stats_counts_thumbs_down_of_those_runs`.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_feedback_sync.py tests/test_activity*.py -q`.
- [ ] **Step 5: Commit** — `feat(level8): the watcher collects every run with the version that served it`

### Task 5: Watch windows, rollback and demotion

**Files:**
- Create: `services/zerolag/zerolag/autonomy/watch.py`, `services/zerolag/zerolag/versions/revert.py`
- Modify: `services/zerolag/zerolag/versions/routes.py` (revert uses `revert.revert_to`), `services/zerolag/zerolag/autonomy/watcher.py` (`advance`), `services/zerolag/zerolag/autonomy/store.py`
- Test: `services/zerolag/tests/test_level8_watch.py`

**Interfaces:**
- Consumes: Task 2's models and `history`, Task 4's `window_stats`.
- Produces:
  - Constants in `watch.py`: `WINDOW_RUNS = 30`, `WINDOW_DAYS = 7`, `WINDOW_MIN_HOURS = 24`, `JUDGE_MIN_RUNS = 20`, `BASELINE_DAYS = 7`, `FAILED_RISE = 0.10`, `COUNT_MIN = 3`, `COST_RISE = 0.5`, `REPEAT_DAYS = 14`.
  - `watch.verdict(new: Stats, base: Stats) -> str | None` — pure; the first rollback reason key: `"failed"`, `"thumbs_down"`, `"tool_errors"`, `"refused"`, `"cost"`, or None. Cost compares only when both means exist.
  - `watch.open_for_event(db, event: DeployEvent) -> ReleaseWatch | None` — called by `advance` for the newest event without a watch: none for actor `agent`; closes any open watch as `replaced`; kind `rules` when the version's kind is `improve` and its plan version equals the previous version's, else `owner`; carries `improvement_id` and `gate_passed` from the approved improvement.
  - `advance(app, project_id, now)` for a `watching` watch: stats since `started_at`; once `runs >= JUDGE_MIN_RUNS`, `verdict` against the previous version's last `BASELINE_DAYS` before `started_at`. A reason on a `rules` watch → `rollback`; a reason on an `owner` watch → one `watch_report` notice saying what got worse (`state["reported"] = true`), and the window goes on to close by the rule below. When `(runs >= WINDOW_RUNS or age >= WINDOW_DAYS) and age >= WINDOW_MIN_HOURS`: close `clean`, or `not_enough` when `runs < JUDGE_MIN_RUNS`; a `rules` watch with `gate_passed` adds 1 to `clean_releases`; a `watch_report` notice either way.
  - `revert.revert_to(app, project_id, number, actor, reason) -> None` — the body of today's revert route (pin, close stale improvements, mark reverted, `record_change("revert", actor=actor, reason=reason)`, `record_live` for employees, redeploy a deployed agent with `actor`). The route calls it with `actor="owner"`.
  - `watch.rollback(app, watch, reason_key)`: `revert_to(previous_number, actor="agent", reason=<plain sentence>)`; up to 5 bad runs of the window (failed or rated down) become `FeedbackItem(source="rollback", rating="down")` with their input and output (no sorter call); `demote(...)`; close `rolled_back`; a `rolled_back` notice (emailed). A redeploy failure closes `rollback_failed` with one `rollback_failed` notice; it isn't retried.
  - `autonomy.store.demote(db, project_id, now) -> bool` — standing `suggest`, `clean_releases = 0`; when the previous `last_rollback_at` is within `REPEAT_DAYS`, also `paused_after_rollbacks = True` and a `paused` notice; then `last_rollback_at = now`. Returns whether it paused.
  - The owner's Revert away from a current `improve` version with an open `rules` watch closes it `undone` and calls `demote`.
- Rollback reason sentences (exact): `failed`: "More runs failed on v{n} than on v{p}."; `thumbs_down`: "More replies were rated down on v{n} than on v{p}."; `tool_errors`: "Tools failed more often on v{n} than on v{p}."; `refused`: "More of v{n}'s actions were declined than v{p}'s."; `cost`: "v{n} cost over 50% more per run than v{p}." Change summary: "Rolled back to v{p} by itself: {sentence}"

- [ ] **Step 1: Write the failing tests**
  - `test_verdict_rules` (table-driven: failed share 5%→16% → `failed`; 5%→14% → None; downs 1/20 → 2/20 → None (fewer than 3); 1/20 → 3/20 → `thumbs_down`; baseline 0 downs, 3 now → `thumbs_down`; cost +51% → `cost`; cost unknown on one side → None).
  - `test_window_waits_for_24_hours_even_at_30_runs`.
  - `test_window_with_19_runs_closes_not_enough_at_7_days` (Review Focus 4).
  - `test_rules_release_that_gets_worse_rolls_back` (deployed agent, fake target: v2 `improve` watch, 20 runs with 30% failed vs 5% → v1 pinned and redeployed with actor `agent`, change actor `agent`, watch `rolled_back`, standing `suggest`, clean_releases 0, a `rolled_back` notice, ≤ 5 `rollback` feedback items).
  - `test_owner_rebuild_that_gets_worse_is_reported_not_undone`.
  - `test_owner_deploy_during_a_watch_replaces_it` (Review Focus 1).
  - `test_failed_rollback_redeploy_is_reported_once` (Review Focus 2: target raises; two ticks → one notice, outcome `rollback_failed`).
  - `test_clean_window_counts_a_clean_release_only_when_gate_passed`.
  - `test_second_rollback_within_14_days_pauses`.
  - `test_owner_undo_demotes`.
  - `test_rollback_feedback_never_becomes_an_anchor` (plan 1 `load_anchors` ignores source `rollback`).
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_versions*.py tests/test_improve*.py tests/test_feedback*.py -q`.
- [ ] **Step 5: Commit** — `feat(level8): watch every release and roll back a rules change that makes things worse`

### Task 6: Shadow and canary for AI employees

**Files:**
- Create: `services/zerolag/zerolag/autonomy/shadow.py`
- Modify: `services/zerolag/zerolag/improve/routes.py` (employee approve), `services/zerolag/zerolag/autonomy/watcher.py`
- Test: `services/zerolag/tests/test_level8_shadow.py`

**Interfaces:**
- Consumes: `employees.replay.replay_cases`, `employees.feedback.read_job`, `versions.score.score_reply`, Task 5's `rollback`/`demote`.
- Produces:
  - `shadow.SHADOW_JOBS = 3`, `shadow.CANARY_JOBS = 5`, `shadow.CANARY_BAD = 2`.
  - `shadow.reaches_outside(plan: EmployeePlan) -> bool` — true when the plan grants any app.
  - Employee approve: the new version is created as today. When `reaches_outside`, the previous version stays pinned (jobs keep using it) and a `shadow` watch opens for the new number; otherwise the new version becomes current, `record_live` is written, and a `canary` watch opens. The approve answer says which ("v{n} will try the next 3 jobs alongside v{p} first." / "v{n} takes the next 5 jobs; Zerolag watches them.").
  - `shadow.advance_shadow(app, watch, now)`: for up to 3 jobs on the live version that finished `done` after `started_at` and aren't in `state["shadow"]`: replay the job's conversation with the candidate's rules (every action faked, as Level 7's replay), score the live answer and the candidate's with `score_reply`; a lower candidate score is re-scored once. Stored per job: `{"jobId", "live", "candidate"}`. Any job still worse → close `shadow_failed`, `demote`, a `shadow_failed` notice (emailed); the candidate version stays unused. 3 jobs not worse → pin the new version, `record_live`, stage `canary`. Skipped while the owner is at the daily cap.
  - `shadow.advance_canary(app, watch, now)`: the first 5 jobs on the new version; a job is bad when it ended `error`, is rated down, or had a refused approval. `CANARY_BAD` bad → `rollback` with outcome `canary_failed` and a `canary_failed` notice. 5 jobs with fewer → stage `watching` (Task 5 takes over, the window counting from release).

- [ ] **Step 1: Write the failing tests** (scripted model seam from `test_employee_replay.py`)
  - `test_employee_with_apps_shadows_first` (approve → previous stays current, watch `shadow`).
  - `test_employee_without_apps_goes_to_canary`.
  - `test_shadow_passes_after_three_jobs_not_worse` (→ new version pinned, stage `canary`, a `deploy_events` row).
  - `test_shadow_worse_once_after_rescore_fails` (→ `shadow_failed`, standing `suggest`, old version still current, notice).
  - `test_shadow_never_runs_a_real_tool` (the replay's tool calls are faked: no gateway tool call is made).
  - `test_canary_two_bad_jobs_roll_back`, `test_canary_clean_moves_to_watching`.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_employee*.py -q` and `scripts/check py`.
- [ ] **Step 5: Commit** — `feat(level8): AI employees try a new version alongside, then on a few jobs, before it's theirs`

---

## Batch C — tell the owner

### Task 7: Notices, email and the kill switch

**Files:**
- Create: `services/zerolag/zerolag/autonomy/notices.py`, `services/zerolag/zerolag/autonomy/mail.py`
- Modify: `services/zerolag/zerolag/config.py`, `.env.example`, `services/zerolag/zerolag/autonomy/routes.py`, `services/zerolag/zerolag/autonomy/watcher.py`, `services/zerolag/zerolag/home/routes.py`
- Test: `services/zerolag/tests/test_level8_notices.py`

**Interfaces:**
- Produces:
  - Settings: `smtp_host: str | None`, `smtp_port: int = 587`, `smtp_user: str | None`, `smtp_password: SecretStr | None`, `smtp_from: str | None` (env `ZEROLAG_SMTP_HOST/PORT/USER/PASSWORD/FROM`); `email_ready` = host and from are set.
  - `notices.add(db, owner_id, project_id, kind, title, body, email: bool) -> Notice` — `email_status` `pending` when `email` and `email_ready`, else `none`. Emailed kinds: `rolled_back`, `rollback_failed`, `shadow_failed`, `canary_failed`, `paused`. In-app only: `watch_report`, `rebuild_warning`.
  - `mail.send(settings, to: str, subject: str, body: str) -> None` — stdlib `smtplib` in `asyncio.to_thread`; port 465 → `SMTP_SSL`, else `SMTP` + `starttls()` when the server offers it; login when a user is set; 20-second timeout; plain text.
  - `notices.drain(app, now)` (called by the watcher tick): up to 20 `pending` emails whose `next_email_at` is due; on failure `email_attempts += 1`, retry after 5, 30, then 120 minutes; after 3 failures `failed`. Logs the exception's class only.
  - Routes (session only): `GET /api/notices?unread=true` (newest first, 50), `POST /api/notices/{id}/read`, `POST /api/notices/read-all`; `GET /api/self-improvement` → `{"paused": bool, "emailReady": bool}`; `PUT /api/self-improvement` `{"paused": bool}` sets `User.self_improvement_paused`. `PUT /api/projects/{id}/autonomy` accepts `{"resume": true}` to clear `paused_after_rollbacks`.
  - `autonomy.store.improvements_allowed(db, project_id) -> bool` — false when the account is paused, the agent's mode is `off`, or `paused_after_rollbacks`; plan 3's triggers read it. Watching and rollback ignore it.
  - Home's "needs you" includes unread `rolled_back`, `rollback_failed`, `shadow_failed`, `canary_failed`, `paused` notices; its feed includes the rest.
  - The autonomy GET gains `watch: {version, previous, kind, stage, runs, runsNeeded: 30, startedAt, shadow: {done, of: 3}, canary: {done, of: 5}} | null` and `pausedAfterRollbacks`.

- [ ] **Step 1: Write the failing tests**
  - `test_rollback_notice_is_emailed_when_smtp_is_set` (a fake `mail.send` records the call; body contains the agent name and version numbers and no feedback text).
  - `test_without_smtp_notices_stay_in_app` (`email_status == "none"`).
  - `test_failed_email_is_retried_three_times_then_failed` (Review Focus 5; the password never appears in captured logs).
  - `test_notices_api_lists_and_marks_read` (another owner's notice is 404).
  - `test_kill_switch_blocks_improvements_but_not_watching` (`improvements_allowed` false; a watch still advances).
  - `test_resume_clears_paused_after_rollbacks`.
  - `test_home_needs_you_shows_a_rollback`.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_home*.py tests/test_route_sweep.py tests/test_commit_before_response.py -q`.
- [ ] **Step 5: Commit** — `feat(level8): notices in Zerolag and by email, and a switch to pause self-improvement`

### Task 8: Studio, README and the levels status

**Files:**
- Create: `apps/studio/components/studio/release-watch.tsx`, `apps/studio/lib/data/notices.ts`, `apps/studio/tests/release-watch.test.tsx`, `apps/studio/tests/notices.test.tsx`
- Modify: `apps/studio/components/studio/self-improvement.tsx`, `apps/studio/lib/data/autonomy.ts`, `apps/studio/components/studio/project-changes.tsx`, `apps/studio/lib/data/changes.ts`, the Home page and Settings page under `apps/studio/app/(studio)/`, `README.md`, `docs/agent-builder-capability-levels.md` (status note only)

**Interfaces:**
- Consumes: Task 7's routes and the autonomy GET's `watch`; the change JSON's `actor`, `reason` and `check`.
- Copy (exact):
  - Watching: "Watching v{n} on real runs: {runs} of 30. It goes back to v{p} by itself if things get worse." For an `owner` watch: "Watching v{n} on real runs: {runs} of 30. Zerolag will tell you if things get worse."
  - Shadow: "v{n} is trying the next 3 jobs alongside v{p}: {done} of 3 done. Nothing it does reaches outside."
  - Canary: "v{n} is taking the next 5 jobs: {done} of 5 done."
  - Undo button (on a watched `improve` version): "Undo" → calls the existing revert with `previous`; confirm text "Go back to v{p}? Automatic releases start over."
  - Paused after rollbacks: "Self-improvement is paused for this agent after two rollbacks in 14 days." with a "Turn back on" button.
  - Changes: an `agent` change shows "by itself" next to the time, and its `reason`; a version with `check.warnings` shows "Checked against your tests: {rule texts joined}." and a link to the scorecard.
  - Settings: a "Pause self-improvement" switch with "Agents stop improving by themselves. Watching and rolling back keep running."; when `emailReady` is false: "Email isn't set up on this Zerolag, so notices appear only here."
  - Home: notices in "Needs you" and the feed, each marked read when opened.
- README: a "Watch and roll back" paragraph under Level 8 (what is watched, the thresholds, shadow and canary, email settings). The levels doc's Level 8 status note says plans 1–2 are built and plan 3 is next.

- [ ] **Step 1: Write the failing tests** — `release-watch.test.tsx` (each stage's copy; Undo calls revert with `previous`; paused banner and Turn back on); `notices.test.tsx` (list, mark read); a `project-changes` case for `by itself` and the check line; a Settings case for the switch and the no-email sentence.
- [ ] **Step 2: Run them; they fail.** `cd apps/studio && npx vitest run tests/release-watch.test.tsx tests/notices.test.tsx`
- [ ] **Step 3: Implement.** Follow `apps/studio/AGENTS.md`; reuse plan 1's `self-improvement.tsx` patterns and existing Studio components.
- [ ] **Step 4: Run them; they pass,** then the full `PATH=/opt/homebrew/opt/node@24/bin:$PATH scripts/check`.
- [ ] **Step 5: Commit** — `feat(studio): release watch, Undo, notices and the self-improvement switch`
