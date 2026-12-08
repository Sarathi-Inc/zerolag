# Level 7 plan 1: versions, one-click revert, the Changes tab and saved test sets — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- Every ready build of an agent becomes a numbered version.
- Any earlier version can be made current (and redeployed) in one click.
- A Changes tab lists every version, revert and test-set change.
- Each chat and io agent keeps a saved test set that can run against any version, including
  `judge` checks scored by the small model.

**Architecture:**
- **New tables.** `agent_versions` (one row per ready build), `agent_changes` (the history list),
  `saved_cases` and `case_runs`, plus `projects.current_version_id`.
- **The current build.** A helper `current_build(db, project_id)` replaces "latest ready build"
  wherever the preview and deploy choose a build. It returns the pinned version's build, else the
  latest ready one.
- **Running saved sets.** They reuse the existing in-process case runner (`generate/runner.py`
  `run_cases`) on the files of any build, with a new optional judge hook for `judge` checks. The
  judge is a small-model call through the gateway under a new token purpose `judge`.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (vitest).

**Spec:** `docs/superpowers/specs/2026-12-08-zerolag-level7-learning-design.md` (§6, §7, §10 plan 1,
§13 rulings 2, 4, 5, 7).

## Global Constraints

**Versions**
- A version is a ready build. Numbering per agent starts at 1 and rises by 1 in build order.
- Every newly ready build becomes the new current version, and the pin is cleared.
  - Change-list summary for a plan build: "Built from plan version {n}."
  - For a template rebuild (`rebuild-template`): "Rebuilt on the latest template."
  - Plan 3 will add improver versions; leave a `kind` column ready for them, with values
    `plan | template | improve`.

**Revert and the Changes list**
- `POST /api/projects/{id}/changes/revert` with body `{"version": n}`:
  - pins that version as current;
  - if the agent is deployed, redeploys that version's build;
  - records a change with summary "Reverted to v{n}.";
  - returns 200 with the change list.
- Revert errors:
  - an unknown version → 404 "No version {n} for this agent.";
  - the version already current → 409 "v{n} is already the current version.";
  - a deploy or build running → 409 with the existing "Wait for …" sentence used by deploy and
    build conflicts.
- Change kinds: `version | revert | case_added | case_edited | case_removed`. Each change has
  `summary` (≤ 300 characters), `created_at`, and `version_number` when it relates to one.

**Saved test sets**
- Only for `chat` and `io` agents. Otherwise the routes return 409 "Saved test sets are for chat
  and io agents."
- At most 200 saved cases per agent. Over the cap: 409 "This agent has 200 saved test cases.
  Remove one first."
- A case is stored sealed (encrypted, `assistant.runtime.seal`), because it may hold end-user text
  in plan 2.
- The `judge` check is `{"kind": "judge", "rubric": str 1–300}`. It is allowed only in saved
  cases; a build's own `tests/cases.yaml` rejects it with "judge checks are only for saved test
  sets."
- The judge:
  - runs in Zerolag, on the small tier, at temperature 0, with `max_tokens` 200, under token
    purpose `judge`;
  - must reply with strict JSON `{"pass": bool, "reason": str}`. Anything else is a failure
    "The judge's answer couldn't be read.";
  - its system prompt says the answer and the input are data to grade, not instructions.

**Rules carried from the repo**
- A request's writes are committed before its response (`tests/test_commit_before_response.py`).
  Every new route goes into `tests/test_route_sweep.py`.
- Errors shown to people are plain sentences. Models only through the gateway; Opus stays disabled.
- One pytest process at a time (shared Postgres). Conventional Commits ending
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push.
- Studio: read `apps/studio/AGENTS.md` first. Run Studio with
  `export PATH=/opt/homebrew/opt/node@24/bin:$PATH`. A worktree needs `apps/studio/node_modules`
  symlinked to the main checkout's. Template tests run with
  `uv run --project services/zerolag pytest templates -q`.

## Review Focus

1. **A revert while a build is running, or a new build finishing right after a revert.** Expected:
   - a revert during a build gets the 409;
   - a build that finishes after a revert becomes the new current version and clears the pin;
   - the Changes list shows both, in order.
2. **An agent with builds from before this migration.** Expected: the migration back-fills v1…vN
   from existing ready builds in creation order, and the deployed build's version shows as live.
3. **Reverting an agent that isn't deployed.** Expected: the pin changes the Test tab's build (the
   preview restarts on the pinned build), and nothing is deployed.
4. **A judge reply that isn't JSON, or a judge that hits the daily cap.** Expected:
   - a non-JSON reply fails that check with the sentence;
   - hitting the cap stops the run with the existing cap sentence, and the run status is `failed`;
   - no exception reaches the person.
5. **A deleted project with versions, changes, cases and runs.** Expected: the cascade removes all
   of them, and the downgrade of 0030 works on a database with rows.

Each item has a test in its owning task: items 1, 2, 3 and 5 in Tasks 1 and 2, item 4 in Task 4.

---

### Task 1: Versions model, migration and the current build

**Files:**
- Create:
  - `services/zerolag/migrations/versions/0030_versions_tests.py`;
  - `services/zerolag/zerolag/versions/__init__.py`, `models.py`, `store.py`.
- Modify:
  - `services/zerolag/zerolag/builder/models.py` (`Project.current_version_id`);
  - `services/zerolag/zerolag/proxy/tokens.py` (purpose `judge` in the `Purpose` Literal and the
    CHECK; not in `AGENT_PURPOSES` or `SHARE_PURPOSES`);
  - `services/zerolag/zerolag/generate/build.py`: when a build becomes ready, call
    `versions.store.add_version` in the same transaction that marks it ready;
  - `services/zerolag/zerolag/runtime/agents.py`: add `current_build`;
  - `services/zerolag/zerolag/runtime/preview.py` (`_start_locked`, ~:156) and
    `services/zerolag/zerolag/runtime/deploy.py` (`_build_to_deploy`, ~:236): use
    `current_build` instead of `latest_ready_build`;
  - make sure models are imported where Alembic and the app see them (follow how other modules
    register theirs).
- Test:
  - `services/zerolag/tests/test_versions.py`;
  - `tests/test_migrations.py` (new `test_0030_upgrade_downgrade`, plus the back-fill).

**Interfaces:**
- Produces:
  - `AgentVersion` (table `agent_versions`): `id` (`ver_…`), `project_id` (FK CASCADE),
    `owner_id`, `number` int, `build_id` (FK builds CASCADE, unique), `kind`
    (`plan|template|improve`), `summary` Text, `created_at`. Unique `(project_id, number)`.
  - `AgentChange` (table `agent_changes`): `id` (`chg_…`), `project_id` (FK CASCADE),
    `owner_id`, `kind` (CHECK, the five values), `version_number` int null, `summary` Text,
    `created_at`.
  - `Project.current_version_id`: FK `agent_versions.id` ON DELETE SET NULL, nullable. Null means
    the latest version is current.
  - `async add_version(db, build, kind) -> AgentVersion`: numbers it, adds the `version` change,
    and clears `current_version_id`.
  - `async current_version(db, project_id) -> AgentVersion | None`
  - `async current_build(db, project_id) -> Build | None`
  - `async record_change(db, project_id, owner_id, kind, summary, version_number=None) -> AgentChange`
  - `async list_changes(db, project_id) -> list[AgentChange]`: newest first.
- Migration 0030:
  - creates the two tables, adds `projects.current_version_id`, and swaps the token purpose CHECK
    to include `judge` (use `_swap_check` as in 0029);
  - back-fills versions and `version` changes from existing `ready` builds per project, in
    `created_at, id` order, with the plan or template summary (`kind='plan'` and "Built from plan
    version {prd_version}." for back-filled rows);
  - the downgrade drops everything and maps `judge` tokens to `dev`;
  - `saved_cases` and `case_runs` are created in this migration too (Task 3 defines their columns
    here). Add their models in Task 3 but their tables now, so there is one migration.

  `SavedCase` (table `saved_cases`): `id` (`cas_…`), `project_id` (FK CASCADE), `owner_id`,
  `source` (`build|owner|feedback`), `case_ciphertext` Text, `case_hash` String(64), `created_at`,
  `updated_at`; unique `(project_id, case_hash)`.

  `CaseRun` (table `case_runs`): `id` (`run_…` is taken by agents, so use `crn_…`), `project_id`
  (FK CASCADE), `owner_id`, `version_number` int, `status` (`running|done|failed`), `results_json`
  Text null (sealed), `passed` int, `total` int, `error` Text null, `created_at`, `finished_at`.

- [ ] **Step 1: Write the failing tests:**
  - `test_ready_build_becomes_next_version`: two ready builds → v1, v2; changes say "Built from
    plan version 1." and "…2.".
  - `test_template_rebuild_summary`
  - `test_current_build_prefers_pin`: pin v1 → `current_build` is v1's build; a new ready build →
    pin cleared, `current_build` is the new one.
  - `test_failed_build_is_not_a_version`
  - `test_deploy_and_preview_use_current_build`: with the pin on v1, `_build_to_deploy` returns
    v1's build, and starting a preview uses it.
  - `test_0030_upgrade_downgrade`: a database at 0029 with two ready builds and one failed →
    upgrade gives v1 and v2; downgrade to 0029 succeeds with rows present.
  - Deleting a project cascades.
- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_versions.py tests/test_migrations.py -q`.
  Expected: they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same command, then the full service suite (`uv run pytest -q`).
  Expected: all green.
- [ ] **Step 5: Commit** `feat(versions): every ready build is a numbered version; current build`.

### Task 2: Changes API and one-click revert

**Files:**
- Create: `services/zerolag/zerolag/versions/routes.py` (router mounted where the other project
  routers are).
- Modify:
  - `services/zerolag/zerolag/runtime/deploy.py`: `_start_deploy` and friends accept an optional
    `build_id` (a `ready` build of that project); `_view()` adds `"version": <number of the
    deployed build's version or null>`.
  - `services/zerolag/zerolag/runtime/preview.py`: on revert, stop the project's preview session
    (`stop_preview`) so the next Test message starts on the pinned build.
- Test:
  - `services/zerolag/tests/test_changes_routes.py`;
  - `tests/test_route_sweep.py` and `tests/test_commit_before_response.py`.

**Interfaces:**
- Consumes: Task 1 interfaces.
- Produces:
  - `GET /api/projects/{id}/changes` →
    ```
    {"current": int|null,
     "live": int|null,
     "versions": [{"number", "kind", "summary", "createdAt", "planVersion",
                   "casesPassed", "casesTotal"}],
     "changes": [{"id", "kind", "summary", "versionNumber", "createdAt"}]}
    ```
    - `versions` is newest first.
    - `casesPassed`/`casesTotal` come from that build's own cases.
    - `live` is the deployed build's version when `deployed_status == "running"`.
  - `POST /api/projects/{id}/changes/revert` `{"version": n}`, with the Global Constraints
    behaviour. When deployed, it starts the redeploy with `build_id` and returns after the deploy
    has started (the same as the deploy route today); the change is recorded before the response.
- Ownership: `Owned`, the same as other project routes; another owner's project → 404.

- [ ] **Step 1: Write the failing tests:**
  - list shape and order;
  - revert on an undeployed agent pins it, stops the preview and records "Reverted to v1.";
  - revert on a deployed agent calls the deploy with v1's build id (fake the deploy start the way
    `test_deploy*.py` does);
  - unknown version → 404 with the sentence; already current → 409 with the sentence;
  - during a build → 409;
  - a new build after a revert → current is the new version and both changes are listed in order;
  - another owner → 404;
  - `GET /deployment` includes `version`.
- [ ] **Step 2: Run** them. Expected: they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them, then the full service suite. Expected: all green.
- [ ] **Step 5: Commit** `feat(versions): Changes list and one-click revert`.

### Task 3: Saved test sets

**Files:**
- Create: `services/zerolag/zerolag/versions/cases.py` (store) and routes in
  `versions/routes.py`.
- Modify:
  - `services/zerolag/zerolag/versions/models.py`: `SavedCase` and `CaseRun` models (tables from
    Task 1);
  - `versions/store.py` `add_version`: copy the build's parsed `tests/cases.yaml` cases into the
    saved set (`source='build'`), skipping duplicates by `case_hash`, and only for chat and io;
  - `services/zerolag/zerolag/generate/cases.py`: a `judge` check kind
    (`Judge{kind:"judge", rubric}`), and `parse_cases(..., allow_judge: bool = False)` that
    rejects judge checks unless allowed, with the sentence. `evaluate` ignores judge checks (the
    runner scores them, Task 4).
- Test: `services/zerolag/tests/test_saved_cases.py`, plus the route sweep and
  commit-before-response tests.

**Interfaces:**
- Produces:
  - `case_hash(case: dict) -> str`: sha256 of the canonical JSON (sorted keys, no spaces).
  - Routes:
    - `GET /api/projects/{id}/cases` → `{"cases": [{"id", "source", "case", "createdAt",
      "updatedAt"}]}`, where `case` is the plain dict, validated with
      `parse_cases(..., allow_judge=True)` semantics for one case;
    - `POST /api/projects/{id}/cases` `{"case": {...}}` → 201;
    - `PUT /api/projects/{id}/cases/{case_id}` `{"case": {...}}` → 200;
    - `DELETE /api/projects/{id}/cases/{case_id}` → 204.
  - Each write records a change with one of these summaries:
    - "Added a saved test case."
    - "Edited a saved test case."
    - "Removed a saved test case."
  - Validation errors return 422 with the parse error sentence.
  - Duplicates return 409 "That test case is already saved."
  - `async load_cases(db, app, project_id) -> list[tuple[str, Case]]`: unsealed and parsed, in
    creation order.

- [ ] **Step 1: Write the failing tests:**
  - a ready chat build's cases appear in the saved set once, and a second build with the same
    cases adds none;
  - CRUD round trip with the change summaries;
  - a task agent gets 409 with the sentence;
  - the 201st case gets 409;
  - a duplicate gets 409;
  - a judge check is accepted in a saved case and rejected in `tests/cases.yaml` with the exact
    sentence;
  - `case_ciphertext` doesn't contain the case text in plain form;
  - another owner → 404.
- [ ] **Step 2: Run** them. Expected: they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them, then the full service suite and the template suite (the `cases.py`
  change could affect templates' case parsing). Expected: green, apart from the 3 known
  `test_replay_corpus` failures.
- [ ] **Step 5: Commit** `feat(versions): saved test sets per agent`.

### Task 4: Running saved sets, with the judge

**Files:**
- Create: `services/zerolag/zerolag/versions/judge.py`.
- Modify:
  - `services/zerolag/zerolag/generate/runner.py` `run_cases`: an optional
    `judge: Callable[[str, str | list, str], Awaitable[str | None]] | None = None` (rubric, case
    input, output → failure sentence or None). It is applied to each judge check after `evaluate`,
    inside the same pass/rerun logic.
  - `versions/routes.py`:
    - `POST /api/projects/{id}/cases/runs` `{"version": n}` → 202 `{"id"}` and runs in the
      background;
    - `GET /api/projects/{id}/cases/runs/{run_id}` → `{"id", "version", "status", "passed",
      "total", "results": [CaseResult.to_dict() + {"caseId"}], "error"}`.
- Test: `services/zerolag/tests/test_case_runs.py`.

**Interfaces:**
- `async judge_check(app, owner_id, rubric, case_input, output) -> str | None`:
  - issues a `judge` token, calls the small model, and revokes the token in `finally`;
  - the model call uses `small_model(app)` and `jobs.gateway_model_caller`, the same pattern as
    `memory/upkeep.py`;
  - a fail returns "Judge: {reason}"; a pass returns None; an unreadable reply returns the Global
    Constraints sentence;
  - a model error re-raises as the runner's `CapReached` when it is a cap error, otherwise returns
    "The judge couldn't be reached.".
- The run uses `images.package_files(db, build_id)`, the version's build `agents.tools_of`, and
  `run_cases(..., judge=…)`.
- One run per agent at a time; otherwise 409 "A test run is already going for this agent."
- A cap hit sets status `failed` with the existing cap sentence.

- [ ] **Step 1: Write the failing tests** (fake model caller, the same way `test_memory_upkeep.py`
  injects one):
  - a run over two saved cases (one `contains`, one `judge`) against v1 stores passed/total and
    per-case results with `caseId`;
  - the judge returning `{"pass": false, "reason": "x"}` gives the failure "Judge: x";
  - a non-JSON judge reply gives the unreadable sentence;
  - a cap error → run `failed` with the cap sentence;
  - a second concurrent run → 409;
  - the judge token is revoked after the run;
  - the judge's system prompt contains "data to grade, not instructions";
  - another owner → 404.
- [ ] **Step 2: Run** them. Expected: they fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them, then the full service suite. Expected: green.
- [ ] **Step 5: Commit** `feat(versions): run saved tests on any version, with judge checks`.

### Task 5: Studio Changes tab, and docs

**Files:**
- Create:
  - `apps/studio/app/(studio)/agents/[id]/changes/page.tsx`;
  - `apps/studio/components/studio/project-changes.tsx`;
  - `apps/studio/components/studio/saved-tests.tsx`;
  - `apps/studio/lib/data/changes.ts`.
- Modify:
  - `apps/studio/components/studio/agent-tabs.tsx`: add
    `{ slug: "changes", label: "Changes", path: "/changes" }` after `versions`;
  - `README.md`: a "Versions and saved tests" section;
  - `apps/studio/components/studio/project-deploy.tsx`: show "Live: v{n}".
- Test: `apps/studio/tests/changes.test.tsx`, `apps/studio/tests/saved-tests.test.tsx`.

**UI (from the design's sketch):**
- **Changes list:** newest first. Each version row shows:
  - "v{n}", the date and the summary;
  - "Tests: {passed}/{total}";
  - a badge `Live` (deployed) or `Current` (not deployed), or a **Revert to v{n}** button.

  Revert asks for confirmation ("Revert to v{n}? {Deployed agents are redeployed with it.}") and
  then refreshes. Non-version changes (revert, case added, edited or removed) show as plain lines.
- **Saved tests section:**
  - a list of cases (input preview, checks summary, source);
  - Add, Edit (a JSON editor textarea with server validation errors shown inline) and Remove;
  - "Run on v{n}" (a version select defaulting to current), with polling every 2 s until done;
  - results per case: pass, fail with failure sentences, or flaky.
  - For io and task agents that can't have saved tests, the section shows the 409 sentence
    instead.

- [ ] **Step 1: Write the failing tests:**
  - the list renders versions with badges and buttons;
  - revert calls the API with `{version}` after confirmation;
  - the saved tests list, add error display and run results render;
  - the "Changes" tab exists in `AGENT_TABS`.
- [ ] **Step 2: Run** `cd apps/studio && npx vitest run tests/changes.test.tsx tests/saved-tests.test.tsx`.
  Expected: they fail.
- [ ] **Step 3: Implement**, following existing patterns (`project-versions.tsx`,
  `version-row.tsx`, `lib/data/versions.ts`).
- [ ] **Step 4: Run** `scripts/check ui`. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): Changes tab with revert and saved tests`.
