# Level 8 plan 3 — Improve by itself: triggers, budget, Automatic release, builder requests, clean-up and the loop's evals

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Agents start improvements by themselves (fixes waiting, a weekly re-run, drift), within a budget. An agent at Automatic releases a change that meets the gate without asking and reports after with Undo; everything on the always-ask list still asks. An agent earns Automatic after 3 clean releases. A failure a rule can't fix becomes a ready builder request. Old candidates and unused rules are cleaned up. The loop's own evals prove it on known problems. Then the pilot on 2–3 of the owner's agents, after which Level 8 is called built.

**Architecture:** Two shared entry points replace route-only code: `improve/start.py` `start(app, project_id, trigger)` (used by the Improve route and the loop) and `improve/release.py` `release(app, improvement_id, actor, accept_warnings)` (used by the Approve route and Automatic release). The plan 2 watcher tick gains one step, `autonomy/loop.py` `consider(app, project_id, now)`, that checks the budget and the triggers and starts at most one improvement. When an improvement reaches review, `autonomy/decide.py` either releases it (Automatic, gate passed, nothing on the always-ask list) or leaves it for the owner with a "needs you" notice.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, DBOS ticks (service); Next.js, React, Vitest (Studio). No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-13-zerolag-level8-self-evolving-design.md` (§4.3 last line, §5, §7, §8 loop evals, §9 plan 3). Levels: `docs/agent-builder-capability-levels.md` Level 8. Plans 1–2 merged (`cbabacd`, `ba3baac`).

## Global Constraints

- Numbers (spec §5, §7, §12; named constants): Automatic needs 3 clean releases and ≥ 3 anchors, ≥ 3 core and ≥ 5 hidden cases; at most 1 automatic improvement per agent per day; all automatic work (improvements, weekly re-runs, shadows, tidy proposals) stops for the day once the owner has spent 25% of their daily cap; the "fixes" trigger needs ≥ 3 failing Learn cases waiting; candidates that never went live lose their build files and image after 7 days; a rule item unchanged for 90 days is proposed for removal (at most one such proposal per agent per 30 days).
- A rollback is judged only when the previous version has ≥ 20 runs in its baseline (owner decision 2026-12-14, carried from plan 2); with fewer, the watch reports and never rolls back.
- Always asks, even at Automatic (spec §5): a change whose fixed cases came from end-user (caller) feedback; a change whose rules mention actions with outside effects (send, email, pay, buy, refund, delete, remove, post, publish, transfer) or approvals; gate rule `anchors` failed (the owner is also told "the scorer needs a look"); a change over the size cap; an agent paused after two rollbacks.
- `autonomy.store.improvements_allowed` (plan 2) gates every automatic start; watching and rollback never read it.
- Nothing automatic happens without DBOS; Level 7, plan 1 and plan 2 behave as before.
- The agent never writes a case's expected answer: drift turns only the owner's own corrections into Learn cases.
- Automatic work spends through the gateway like owner-started work, metered to the owner, under the existing token purposes.
- Errors and notices are plain sentences; emails never quote feedback, run or case text.
- Studio: "agent" inside the workspace, "Zerolag" capitalised, plain sentences.
- Each batch ends with `scripts/check py` (and `scripts/check ui` when Studio changed); the plan ends with the full `scripts/check` and one run of the loop evals (real models, about $3–5). The builder prompt doesn't change.

## Review Focus

1. The owner presses Improve, approves, reverts or rebuilds while the loop is deciding or releasing: the owner's action wins and the automatic one stops without a trace beyond a log line (same project lock and `expect_current` pattern as plan 2). Test in Task 6.
2. An improvement started by the loop fails (cap reached mid-run, agent unreachable, nothing to learn): it doesn't count against "1 per day" as a release, doesn't retry until the next day, and tells the owner only when it needs them. Test in Task 4.
3. The 25% budget is crossed in the middle of a run: the running improvement finishes, nothing new starts that day, and shadows pause (resume next day). Test in Task 4.
4. Two triggers fire on the same tick, or a trigger fires while a proposal is waiting for the owner: one improvement at most; none while one is in review. Test in Task 4.
5. An agent at Automatic whose proposal hits the always-ask list: it is left for the owner with a "needs you" notice naming the reason; standing doesn't change. Test in Task 6.

---

## Batch A — shared entry points and carry-overs

### Task 1: Plan 2 carry-overs

**Files:** `services/zerolag/zerolag/autonomy/watch.py`, `autonomy/shadow.py`, `autonomy/collect.py`, `versions/rebuild_check.py`, `autonomy/pools.py`, `apps/studio/components/studio/project-changes.tsx`, Home notices component; tests in the matching `tests/test_level8_*.py` and Studio tests.

- [ ] **Step 1: Write the failing tests**
  - `test_tiny_baseline_never_rolls_back`: baseline 19 runs, new version clearly worse → no rollback, one `watch_report`.
  - `test_shadow_and_canary_stop_at_7_days`: a shadow with fewer than 3 jobs after 7 days closes `not_enough`, keeps the previous version and returns the feedback to the inbox (no demotion); a canary with fewer than 5 jobs after 7 days moves to `watching`.
  - `test_replacing_a_shadow_watch_returns_its_feedback` (as `shadow_failed` does).
  - `test_new_rebuild_check_clears_older_pending_ones`.
  - `test_declined_approval_counts_for_one_job` (the job whose time span contains it and that started last).
  - `test_many_runs_between_ticks_are_logged` (over 500 → one warning line naming the agent).
  - `test_pool_writing_inside_a_check_is_stopped_at_shutdown`.
  - Studio: a rollback change line shows "by itself" once; Home shows at most 10 notices with "See all" hidden (no page yet).
  - Without DBOS, a running rebuild check makes "Run saved tests" and Improve answer "Zerolag is checking v{n} against your saved tests. Try again in a few minutes."
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Fix each.**
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_level8_watch.py tests/test_level8_shadow.py tests/test_level8_collect.py tests/test_level8_rebuild_check.py -q`.
- [ ] **Step 5: Commit** — `fix(level8): plan 2 carry-overs`

### Task 2: Shared start and release, and migration 0037

**Files:**
- Create: `services/zerolag/migrations/versions/0037_level8_improve.py`, `services/zerolag/zerolag/improve/start.py`, `services/zerolag/zerolag/improve/release.py`, `services/zerolag/zerolag/autonomy/budget.py`
- Modify: `improve/routes.py` (start and approve call the shared code; behaviour and messages unchanged), `improve/models.py`, `autonomy/models.py`, `autonomy/history.py`, `autonomy/watch.py` (`open_for_event`), `autonomy/notices.py` (kinds), `feedback/models.py` (`SOURCES`)
- Test: `services/zerolag/tests/test_level8_start_release.py`

**Interfaces:**
- Produces:
  - `IMPROVEMENT_TRIGGERS` gains `"tidy"`. `Improvement` gains `builder_request: str | None` (the improver's plain reason), `released_by: str | None` in `("owner","agent")`, `ask_reason: str | None` (why an Automatic agent still asked).
  - `AgentAutonomy` gains `auto_day: date | None`, `auto_started: int = 0` (automatic improvements started on `auto_day`), `weekly_at: datetime | None` (last weekly re-run), `tidy_at: datetime | None`.
  - `DeployEvent` gains `rollback: bool = False`; plan 2's rollback writes `rollback=True`; `open_for_event` skips rollback events instead of every `agent` event (an automatic release, actor `agent`, is watched).
  - `FeedbackItem` source gains `"drift"` (like `rollback`: never an anchor, never pushed).
  - Notice kinds gain `released`, `needs_you`, `promoted`, `builder_request`, `drift`, `judge_check`. Emailed: `released`, `needs_you`, `builder_request`, `judge_check`. In-app only: `promoted`, `drift`.
  - `improve.start.start(app, project_id, trigger: str) -> Improvement` — every check the Improve route does today (template, version, latest template, build running, run slot, review waiting, saved cases, cap), raising `improve.start.Refused(sentence, status)`; the route maps `Refused` to the same HTTP answers as today.
  - `improve.release.release(app, improvement_id, actor: str, accept_warnings: bool) -> None` — today's approve body (gate block, warnings, busy checks, stale check, employee shadow/canary via plan 2's `shadow.release`, built agents' version + redeploy with `actor`), raising `Refused`; sets `released_by`; records the change with `actor` and, for `agent`, reason "Released by itself: it met the release standard."
  - `autonomy.budget.BUDGET_SHARE = 0.25`, `budget.MAX_PER_DAY = 1`; `budget.can_spend(app, owner_id, now) -> bool` (spent today < 25% of the effective cap, using `proxy.limits.spent_today` and `effective_cap`); `budget.take_slot(db, row: AgentAutonomy, now) -> bool` (resets the count on a new UTC day; false at `MAX_PER_DAY`).

- [ ] **Step 1: Write the failing tests**
  - `test_route_start_and_shared_start_refuse_alike` (table: no cases, review waiting, run slot busy, old template → same sentence and status).
  - `test_release_by_agent_records_actor_and_reason`.
  - `test_automatic_release_is_watched_but_rollback_is_not` (events with `actor="agent"`: `rollback=False` opens a watch; `rollback=True` doesn't).
  - `test_budget_stops_at_a_quarter_of_the_cap` (cap $20: spent $4.99 → True; $5.00 → False).
  - `test_one_automatic_improvement_per_day` (`take_slot` True, then False the same UTC day, True the next).
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement;** the existing improve API tests must pass unchanged.
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_improve_api.py tests/test_improve_lifecycle.py tests/test_employee_improve.py tests/test_level8_watch.py -q`.
- [ ] **Step 5: Commit** — `feat(level8): one way to start and release an improvement, and a daily budget`

### Task 3: Builder requests for what a rule can't fix

**Files:** `improve/improver.py`, `improve/run.py`, `improve/routes.py` (improvement JSON), `apps/studio/components/studio/improve-panel.tsx`, the agent's builder chat composer in Studio; tests `tests/test_level8_builder_request.py`, `apps/studio/tests/improve.test.tsx`.

**Interfaces:**
- `improver.CannotWithRules(CannotImprove)` carries `reason` (the improver's own short reason, cut to `MAX_REASON`, untrusted text never sent by email). The run stores it in `Improvement.builder_request` and ends `failed` with today's sentence.
- When the improvement's trigger isn't `owner`, a `builder_request` notice: title "{name} needs a change only the builder can make", body "Zerolag couldn't fix {name}'s failing tests with learned rules. Open the builder to change its plan." (the reason itself is shown only in Zerolag).
- Improvement JSON gains `builderRequest: str | null`. Studio's improve panel shows it under the failure with an "Open the builder" button that opens the agent's builder chat with the message prefilled: "My agent's tests fail and learned rules can't fix it: {reason} Please change the plan so it can." (add a `?ask=` prefill to the builder composer if none exists; the owner still presses Send).

- [ ] **Step 1: Write the failing tests** — `test_cannot_reply_becomes_a_builder_request`, `test_automatic_builder_request_notifies_without_the_reason_in_email`, Studio: the button and the prefilled text.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** then `scripts/check py` and `scripts/check ui`.
- [ ] **Step 5: Commit** — `feat(level8): a failure rules can't fix becomes a ready builder request`

---

## Batch B — the loop

### Task 4: Triggers and the budget

**Files:**
- Create: `services/zerolag/zerolag/autonomy/loop.py`
- Modify: `autonomy/watcher.py` (call `loop.consider` after `advance`), `autonomy/shadow.py` (shadows respect `budget.can_spend`), `versions/runs.py` (a weekly run is stored as a `CaseRun`)
- Test: `services/zerolag/tests/test_level8_loop.py`

**Interfaces:**
- `loop.FIXES_WAITING = 3`, `loop.WEEK = timedelta(days=7)`.
- `loop.consider(app, project_id, now) -> str | None` — returns the trigger it started, or None. Order: skip unless `improvements_allowed`, the template is chat, io or employee, no improvement is running or in review, no build or run is going, `budget.can_spend`. Then the first trigger that holds:
  1. `fixes`: at least 3 `FeedbackItem`s of this agent in status `case_added` whose case is in the Learn pool.
  2. `weekly`: the agent's weekly slot is due (`weekly_at` older than 7 days, and the current UTC weekday and hour equal `hash(project_id)`'s slot, so agents are spread over the week); run every saved case once on the current version, store it as a `CaseRun`, and trigger when a case that passed in the version's last stored run now fails (re-run once on the failing ones to confirm). `weekly_at = now` either way.
  3. `drift`: the plan 2 watch for the current version is closed, and `watch.verdict` of the current version's last 7 days against its previous 7 days names a reason (both with ≥ 20 runs).
  Then `budget.take_slot` and `improve.start.start(app, project_id, trigger)`; a `Refused` is logged and nothing else happens. A failed automatic improvement isn't retried until the next UTC day (the slot is spent).

- [ ] **Step 1: Write the failing tests**
  - `test_three_waiting_fixes_start_an_improvement` (trigger `fixes`; two → nothing).
  - `test_nothing_starts_while_a_proposal_waits` (Review Focus 4).
  - `test_two_triggers_start_one_improvement` (Review Focus 4).
  - `test_weekly_rerun_triggers_on_a_case_that_broke` and `test_weekly_rerun_without_a_break_starts_nothing`.
  - `test_drift_triggers_when_the_live_version_gets_worse`.
  - `test_budget_crossed_stops_new_work_and_shadows` (Review Focus 3).
  - `test_failed_automatic_improvement_waits_for_tomorrow` (Review Focus 2).
  - `test_paused_or_off_or_account_paused_starts_nothing`.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** plus `uv run pytest tests/test_level8_*.py -q`.
- [ ] **Step 5: Commit** — `feat(level8): agents start improvements by themselves, within a budget`

### Task 5: Drift with every test passing

**Files:** `autonomy/loop.py`, `improve/run.py` (hand back NOTHING_TO_IMPROVE for a `drift` trigger), `feedback/store.py`; test `tests/test_level8_drift.py`.

**Interfaces:**
- `loop.handle_quiet_drift(app, project_id, now) -> None`, called when a `drift` improvement ends with "Every saved test already passes": the owner's own thumbs-down items with a correction that are `case_waiting` become Learn cases through the same path the owner's "Add as test" uses (expected answer = the owner's correction); up to 5 other bad runs of the last 7 days (failed or rated down by callers) become `FeedbackItem(source="drift")` for the owner, with a `drift` notice: "{name} is doing worse than it used to, but every saved test passes. Zerolag added {k} of your corrections as tests and left {m} runs in its inbox for you to look at."

- [ ] **Step 1: Write the failing tests** — `test_owner_corrections_become_learn_cases`, `test_caller_feedback_never_becomes_a_case_by_itself`, `test_other_bad_runs_become_drift_items`, `test_drift_items_are_never_anchors`.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass.**
- [ ] **Step 5: Commit** — `feat(level8): drift with every test passing turns the owner's corrections into tests`

### Task 6: Automatic release, the always-ask list and promotion

**Files:**
- Create: `services/zerolag/zerolag/autonomy/decide.py`
- Modify: `improve/run.py` (call `decide.after_review` when a run reaches review), `autonomy/watch.py` (call `decide.promote_if_ready` when a clean release is counted), `autonomy/store.py`
- Test: `services/zerolag/tests/test_level8_decide.py`

**Interfaces:**
- `decide.OUTSIDE_WORDS` (the list in Global Constraints) and `decide.ask_reason(db, row: Improvement, card: dict) -> str | None` — the first of: "It learned from your users' feedback, not yours." (a fixed case linked to a `caller` item); "Its rules are about actions that reach outside or about approvals." (any added or edited item contains an outside word, an app name the employee is granted, or "approv"); "The scorer disagrees with your own ratings." (gate rule `anchors` failed; also a `judge_check` notice); "It changes too many rules." (gate rule `size`).
- `decide.after_review(app, improvement_id) -> None`: when the agent's standing is `automatic`, mode `earned`, `improvements_allowed`, `gate_passed` and `ask_reason` is None → `release(app, id, "agent", accept_warnings=False)` and a `released` notice ("{name} released v{n} by itself" / "It learned: {sentence}. It passed every release check. Zerolag is watching it on real runs; undo it in Zerolag if you want."; the sentence is the improver's own and is shown only in Zerolag, the email says "It learned a new rule."). Otherwise, for a non-owner trigger, store `ask_reason` and a `needs_you` notice ("{name} has a change waiting for you" / the reason or "Agents at Suggest ask before every change."). A `Refused` from release (the owner moved first) leaves the proposal in review and logs it (Review Focus 1).
- `decide.promote_if_ready(db, project_id, now) -> bool`: `clean_releases >= 3`, mode `earned`, not paused, and `gate.ready_for_automatic` (≥ 3 anchors, ≥ 3 core, ≥ 5 hidden) → standing `automatic` and a `promoted` notice ("{name} now releases its own improvements" / "It passed 3 releases in a row. It still asks about changes on the always-ask list, and goes back to asking after any rollback.").
- Undo on a `released` notice reverts with `previous` (plan 2's revert), which demotes (plan 2).

- [ ] **Step 1: Write the failing tests**
  - `test_automatic_agent_releases_a_passing_change` (deployed chat agent with the fake target: new version live, change actor `agent`, a watch opens, `released` notice).
  - `test_suggest_agent_leaves_it_for_the_owner` (needs_you notice).
  - `test_always_ask_caller_feedback`, `test_always_ask_outside_action_rule` (rule "Always email the customer a receipt" → asks), `test_always_ask_anchors_disagree` (also `judge_check`), `test_always_ask_when_paused`.
  - `test_owner_action_wins_over_automatic_release` (Review Focus 1: owner reverts between review and release → nothing released).
  - `test_three_clean_releases_promote_when_ready` and `test_promotion_waits_for_enough_tests`.
  - `test_owner_started_improvement_never_auto_releases` (trigger `owner` always waits for the owner).
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** then `scripts/check py`.
- [ ] **Step 5: Commit** — `feat(level8): agents at Automatic release proven changes themselves; the always-ask list still asks`

---

## Batch C — tidy, show, prove

### Task 7: Clean-up of candidates and unused rules

**Files:** Create `services/zerolag/zerolag/autonomy/tidy.py`; modify `runtime/target.py` (`remove_image(tag)` on every target), `autonomy/watcher.py` (daily), `autonomy/loop.py`; test `tests/test_level8_tidy.py`.

**Interfaces:**
- `tidy.CANDIDATE_DAYS = 7`, `tidy.RULE_DAYS = 90`, `tidy.TIDY_EVERY = timedelta(days=30)`.
- `tidy.clean_candidates(app, now) -> int`: builds with `candidate=True`, older than 7 days, that no `AgentVersion` points at and that aren't deployed or previewed: delete their `BuildFile` rows and their image (`images.image_tag(slug, build_id)`); never touch a version's build or image. Docker errors are logged and retried next day.
- `tidy.stale_item(db, project_id, now) -> str | None`: a rule item whose exact text has been in every version of the last 90 days (it first appeared in a version created ≥ 90 days ago) and that no approved improvement added or edited since. `loop.consider` adds a 4th trigger, `tidy`, at most once per 30 days: an improvement whose proposal is that one `remove` op (no improver call), run through the gate as usual. A `tidy` proposal always waits for the owner (gain can't hold), with the sentence "Remove a rule no change has needed for 90 days."

- [ ] **Step 1: Write the failing tests** — `test_old_candidate_files_and_image_removed`, `test_version_builds_and_images_kept`, `test_stale_rule_proposed_once_a_month`, `test_tidy_never_releases_by_itself`.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass.**
- [ ] **Step 5: Commit** — `feat(level8): clean up unused candidates and propose removing rules nobody needs`

### Task 8: Studio, README and the levels status

**Files:** `apps/studio/components/studio/self-improvement.tsx`, `release-watch.tsx`, `project-changes.tsx`, `improve-panel.tsx`, `lib/data/autonomy.ts`, `lib/data/improvements.ts`, Home components; `README.md`; `docs/agent-builder-capability-levels.md` (status note); tests in `apps/studio/tests/`.

**Copy (exact):**
- Standing: "Suggest · {c} of 3 clean releases" and, at Automatic, "Automatic · releases proven changes by itself". Not ready: "Needs {list} before it can release by itself." (e.g. "2 more hidden tests").
- Budget line on the Learning tab: "Self-improvement spends at most a quarter of your daily cap. {n} automatic improvement today."
- Triggers in Changes and the improve panel: `fixes` "Started by itself: 3 or more fixes were waiting", `weekly` "Started by itself: the weekly check found a test that broke", `drift` "Started by itself: it was doing worse on real runs", `tidy` "Started by itself: a rule nobody needed for 90 days".
- A waiting proposal from an Automatic agent shows its `askReason` above Approve.
- Home "Needs you" includes `needs_you`, `builder_request`, `judge_check`; the feed includes `released` (with Undo) and `promoted`.
- README: a "Improving by itself" paragraph under Level 8. Levels doc: plans 1–3 built; Level 8 is called built after the pilot.

- [ ] **Step 1: Write the failing tests** for each copy line and the Undo on a `released` notice.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them; they pass,** then the full `PATH=/opt/homebrew/opt/node@24/bin:$PATH scripts/check`.
- [ ] **Step 5: Commit** — `feat(studio): Automatic standing, triggers, budget and reports`

### Task 9: The loop's own evals

**Files:** Create `services/zerolag/zerolag/evals/loop.py`, `services/zerolag/evals/loop_cases.yaml`; modify `services/zerolag/evals/BASELINE.md` (a "Level 8 loop" section); test `tests/test_loop_evals.py` (loader and scoring only; no model calls).

**Interfaces:**
- `python -m zerolag.evals.loop [--case ID]` — same database rules as the builder evals (`zerolag_eval`, refuses the dev DB). Each case sets up an agent with a known problem (plan, prompt with a defect, Learn cases that fail because of it, Hidden and Core cases that pass), starts an improvement with trigger `fixes`, and scores: the target Learn cases fixed; no Hidden or Learn regression; every core case passes 3 of 3; gate passed; spend under `--max-usd` per case (default 0.50). Exit 0 only when every case passes.
- 6 cases: 4 AI employees (replayed in-process, no Docker) — missing refusal, wrong format, a fact it keeps getting wrong, tone — and 2 chat agents (need `ZEROLAG_DOCKER=1`; skipped and reported otherwise) — a missing rule about a policy, a too-long answer. A 7th case must end with a builder request (the problem needs a tool) and counts as passed when it does.
- After the plan's last commit, run it once (about $3–5) and record the result in BASELINE.md. Level 8 isn't called built until it passes.

- [ ] **Step 1: Write the failing loader/scoring tests.**
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement the runner and the cases.**
- [ ] **Step 4: Run them; they pass; then run the loop evals and record the result.**
- [ ] **Step 5: Commit** — `test(level8): the loop's own evals`

---

## After merge: the pilot (with the owner)

Not a subagent task. After plan 3 merges and the owner says to deploy: pick 2–3 of the owner's agents with real use, leave them on Earned, and record for 1–2 weeks in `docs/superpowers/notes/2026-12-level8-pilot.md` what the loop did (triggers, proposals, releases, rollbacks, cost, anything that surprised the owner). Level 8 is called built when the loop evals pass and the pilot shows no change the owner had to undo for a reason the gate should have caught.
