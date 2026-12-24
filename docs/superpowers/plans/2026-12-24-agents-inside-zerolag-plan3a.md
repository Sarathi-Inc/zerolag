# Agents inside Zerolag, plan 3a: move every agent, then tidy — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One admin action moves every agent that still lives in a container (or only on a data volume) into Zerolag, keeping its version, address and key, and a second action, after the owner has read the report, removes the old volumes, images and leftover Try volumes.

**Architecture:** The move reuses the redeploy path plans 1–2 built and tested (`deploy._start_deploy` → drain, copy, switch, retire) with the agent's *current* deployed build, one agent at a time, inside the API process (it needs the process's in-memory drain guard `task_moves` and its single DBOS executor). Each agent's outcome is a row in a new `agent_moves` table. Tidy is a separate action that only removes what belongs to agents whose move is complete. Both are platform-admin routes with a section on the Studio admin page.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, docker-py (via `runtime/target.py`), Next.js Studio.

**Spec:** `docs/superpowers/specs/2026-12-22-agents-inside-zerolag-design.md` ("Migration of existing agents", "Plans" item 3). Follow-ups: `docs/superpowers/plans/2026-12-22-agents-inside-zerolag-plan1-followups.md`, `docs/superpowers/plans/2026-12-23-agents-inside-zerolag-plan2-followups.md`.

**Why 3a and 3b.** The spec: the move is "run by the release that still has Docker access… The next release removes Docker access and the Docker code." So plan 3 is split. 3a (this plan) ships with Docker still there; it is deployed and run in production. Plan 3b (written after 3a is merged *and* run in production with nothing left to move) removes Docker, the skeletons, vendored tools and drift tests, moves readers to direct table reads, writes feedback straight into the inbox and drops the sync, and picks up the remaining follow-ups.

## Global Constraints

- No integration may notice the move: same slug, same `zla_` key, same `zlp_` use tokens, same request and response shapes (spec anti-goal 1). The move deploys the agent's current `deployed_build_id`, never `current_build()`.
- No agent loses data it had: runs, conversations, per-user memory, feedback, finished tasks (anti-goal 2). Nothing is removed (container excepted, as the redeploy already does) until the agent's move is complete (`legacy_copied_at` set and `deployed_container` native); volumes and images go only in Tidy.
- Tasks running at the cut-over: the existing drain (`MOVE_WAIT_S = 300.0`) then `interrupted` with a note (spec step 3), as on redeploy.
- One move run at a time; one agent at a time inside it; an agent whose deploy is in flight is skipped (`BUSY`), never queued behind.
- An agent that can't move stays on its container, serving as before, and the report says why in a plain sentence.
- Platform admin only (`require_admin`, `users.is_admin`), behind the router's CSRF guard; a request's writes committed before its response.
- Errors and report reasons shown to people are plain sentences; never keys, URLs, headers, container or volume names beyond the agent's name and slug.
- `LocalDocker` only ever touches resources labelled `zerolag.managed=true`; a data volume is removed only when its `zerolag.project` label equals the agent's project.
- Migration number: next free after `0086` (`0087` today); a parallel session that merges first means renumbering.
- Full test runs use `-n 4`. Never live-check on the shared local `zerolag` stack; never give a side stack the Docker socket (its startup would remove the shared stack's managed containers).

## Plan calls

- **P1. In-process admin action, not a separate process.** The spec names a command (`python -m zerolag.agents.migrate`). A second process would start a second DBOS executor and could not set the API's in-memory `task_moves` guard, so the move runs inside the API: `POST /api/admin/agent-moves/move`. `python -m zerolag.agents.migrate` exists as a thin wrapper that prints the pending list and the last report from the database (read-only), so an operator at a shell can see where things stand. Cost if wrong: a shell trigger is added later.
- **P2. Move and Tidy are two actions.** Spec step 4 removes "container, volume and image" right after the switch. Tidy waits until the owner has read the report, so a wrong copy can still be redone from the volume. Cost if wrong: one extra click.
- **P3. Three groups are moved:** (A) served by a container: `deployed_container IS NOT NULL AND deployed_container NOT LIKE 'native/%'` → redeploy with `build_id=deployed_build_id`; (B) native but history copy owed: `deployed_container LIKE 'native/%' AND legacy_copied_at IS NULL AND slug IS NOT NULL` → `deploy._resume_move`; (C) undeployed with a possible volume: `deployed_container IS NULL AND slug IS NOT NULL AND legacy_copied_at IS NULL AND deployed_build_id IS NOT NULL` → `legacy.copy_from_volume(..., UNKNOWN_BUILD, update=False)`, then `legacy_copied_at` set; the agent stays undeployed.
- **P4. A version that can't run inside Zerolag is not moved.** Before group A, `agents.config.for_build(app, deployed_build_id)` must load; a `ValueError` gives outcome `skipped` with "This version can't run inside Zerolag. Open the agent and deploy a newer version." Plan 3b refuses to start while any group A agent remains.
- **P5. Sequential.** Ten container agents in production; a task agent may drain up to 300 s. A run of all of them is bounded by roughly 10 × 5 min and runs in the background (`jobs.run_detached`); the page shows progress row by row.

## Review Focus

1. **A container agent whose deployed build isn't the latest** (owner pinned an older version, or built since deploying): after the move it must still answer from the old build. Test in Task 3 (`test_move_keeps_the_deployed_build_not_the_latest`).
2. **An agent with a failed or exited container** (`deployed_status='failed'`, container kept to answer 503): the move must still copy its history (container files or volume) and keep its key. Test in Task 3 (`test_move_copies_a_failed_agents_history_and_keeps_its_key`).
3. **Move pressed twice, or while the owner is deploying**: no agent is moved twice, nothing is doubled, an owner's in-flight deploy wins. Tests in Task 3 (`test_a_second_move_run_is_refused_while_one_runs`, `test_an_agent_mid_deploy_is_skipped_busy`, `test_running_move_twice_copies_nothing_twice`).
4. **Tidy before the move finished, or for a volume labelled for another project**: nothing is removed. Tests in Task 4 (`test_tidy_leaves_an_agent_whose_move_is_not_complete`, `test_tidy_never_removes_a_volume_labelled_for_another_project`).
5. **The API restarts mid-run**: the run's row ends `interrupted`, agents already moved stay moved, the half-moved one is finished by the existing `deploy.startup` retry, and a new run picks up the rest. Test in Task 3 (`test_a_run_cut_short_by_a_restart_is_marked_and_the_next_run_finishes`).

---

## File structure

- Create `services/zerolag/zerolag/agents/migrate.py` — pending groups, the move run, tidy, the read-only `__main__` report.
- Create `services/zerolag/zerolag/agents/migrate_routes.py` — `/api/admin/agent-moves` routes.
- Create `services/zerolag/migrations/versions/0087_agent_moves.py`; models in `services/zerolag/zerolag/agents/models.py`.
- Modify `services/zerolag/zerolag/runtime/target.py` — two new `DeployTarget` methods, in every implementation.
- Modify `services/zerolag/zerolag/agents/target.py` (`NativeAwareTarget` passes them through), `services/zerolag/zerolag/app.py` (router, startup marking).
- Modify `apps/studio/app/(studio)/settings/admin/page.tsx` + a new component `apps/studio/components/studio/admin/agent-moves.tsx`, `apps/studio/lib/admin.ts` (or the file that holds admin API calls).
- Docs: `docs/deploy-coolify.md` (rollout steps), `CLAUDE.md` (map line), `docs/guide.md` if it mentions moving on redeploy.

---

### Task 1: The `agent_moves` table

**Files:**
- Create: `services/zerolag/migrations/versions/0087_agent_moves.py`
- Modify: `services/zerolag/zerolag/agents/models.py`
- Test: `services/zerolag/tests/agents/test_migrate.py` (new), `tests/test_migrations.py` (existing models-vs-migration check)

**Interfaces:**
- Produces: `AgentMoveRun(id: str "amr_<hex>", kind: "move"|"tidy", started_by: user id, project_id: str|None (set when one agent was asked for), started_at, finished_at: datetime|None, status: "running"|"done"|"interrupted", counts: JSONB NOT NULL DEFAULT '{}')` and `AgentMove(id: str "amv_<hex>", run_id → agent_move_runs.id ON DELETE CASCADE, project_id → projects.id ON DELETE CASCADE, group: "container"|"copy_owed"|"volume"|"tidy", outcome: "moved"|"skipped"|"failed"|"tidied"|"nothing", reason: str|None (plain sentence), counts: JSONB (CopyReport fields: runs, conversations, memories, feedback, tasks, interrupted; tidy: volumes, images), started_at, finished_at)`. Index `(run_id, started_at)`; index `(project_id, finished_at)`.

- [ ] **Step 1:** Write `test_agent_moves_tables_exist_and_cascade` (insert a run and a move for a project; deleting the project deletes the move; deleting the run deletes its moves). Run `uv run pytest tests/agents/test_migrate.py -q` → FAIL (no table).
- [ ] **Step 2:** Add the models and migration 0087 (down revision 0086). Run the test and `tests/test_migrations.py` → PASS.
- [ ] **Step 3:** Commit `feat(agents): record each agent's move in agent_moves`.

### Task 2: Docker target — remove a data volume, list Try volumes

**Files:**
- Modify: `services/zerolag/zerolag/runtime/target.py` (Protocol, `LocalDocker`, `Unavailable`, `FakeTarget`, `InProcessTarget`), `services/zerolag/zerolag/agents/target.py`
- Test: `services/zerolag/tests/test_runtime_target.py`

**Interfaces:**
- Produces: `async def remove_data_volume(self, volume: str, *, project_id: str) -> bool` — removes a deployed data volume (`zl-data-<slug>`, role deployed) only if it carries `zerolag.managed=true` and `zerolag.project == project_id`; returns False when it doesn't exist; raises `VolumeNotTheAgents` when labelled for another project; never removes an unlabelled volume (returns False and logs the name only). `async def preview_volumes(self) -> list[str]` — names of volumes labelled managed with role preview.
- `Unavailable` raises `RuntimeUnavailable` for both; `InProcessTarget` returns False / []; `NativeAwareTarget` delegates.

- [ ] **Step 1:** Tests with mocked docker clients, in the style of the existing `test_local_docker_*`: `test_remove_data_volume_removes_the_agents_own_volume`, `test_remove_data_volume_refuses_another_projects_volume`, `test_remove_data_volume_leaves_an_unlabelled_volume`, `test_remove_data_volume_missing_is_false`, `test_preview_volumes_lists_only_managed_preview_volumes`; and FakeTarget equivalents (`volumes` dict, `volumes_removed`). Run → FAIL.
- [ ] **Step 2:** Implement in every target. Run `uv run pytest tests/test_runtime_target.py -q` → PASS.
- [ ] **Step 3:** Commit `feat(runtime): remove an agent's own data volume and list Try volumes`.

### Task 3: The move run

**Files:**
- Create: `services/zerolag/zerolag/agents/migrate.py`
- Modify: `services/zerolag/zerolag/app.py` (startup: `migrate.startup(app)` marks `running` runs `interrupted`, after `deploy.startup`)
- Test: `services/zerolag/tests/agents/test_migrate.py`, `services/zerolag/tests/agents/task/test_migrate_tasks.py`

**Interfaces:**
- Consumes: `deploy._start_deploy(app, project_id, rotate_key=False, build_id=rt.deployed_build_id, actor="zerolag")`, `deploy.settle(app, project_id)`, `deploy._resume_move(app, project_id, slug, kind)`, `legacy.copy_from_volume(app, project_id, slug, legacy.UNKNOWN_BUILD, update=False, kind=kind)` → `CopyReport | None`, `agents.config.for_build(app, build_id)`, `scope.is_native(name)`, `app.state.deploys` (in-flight deploys), `jobs.run_detached`. Test helpers `legacy_agent` (tests/agents/test_legacy.py) and `legacy_task_agent` (tests/agents/task/legacy_tasks.py) — move them into a shared helper module if both tests need them.
- Produces:
  - `@dataclass(frozen=True) class Pending: project_id: str; name: str; slug: str; group: Literal["container","copy_owed","volume"]; kind: Literal["runs","tasks"]`
  - `async def pending(app) -> list[Pending]` (P3's predicates; `kind` from the deployed build's template; ordered by group then name).
  - `async def start_move(app, user_id: str, project_id: str | None = None) -> str` — creates an `AgentMoveRun(kind="move", project_id=project_id)` and starts `_move_all` detached over `pending(app)` (only that agent when `project_id` is given; `NotPending` when it isn't in the list); raises `MoveRunning` when a run of either kind is `running` in this process (`app.state.agent_move_run`).
  - `async def _move_one(app, run_id: str, p: Pending) -> None` — writes one `AgentMove`. Outcomes: `moved` (with counts), `nothing` (group C with no volume or no file), `skipped` (`BUSY`: "Someone is deploying this agent; move it again in a minute.", or P4's sentence), `failed` (`RuntimeUnavailable`/`LegacyUnreadable`: "Its history couldn't be read, so it stays where it is." — the agent keeps serving from its container).
  - Group A success = after `settle`, `deployed_container` is native and `legacy_copied_at` is set and `deployed_build_id` unchanged; anything else is `failed` with "The move didn't finish; it will be retried when Zerolag next starts." (`deploy.startup` already retries).
  - `async def startup(app) -> None`.
  - Sentences as constants in `agents/migrate.py`: `BUSY`, `CANT_RUN`, `UNREADABLE`, `UNFINISHED`, `RUNNING` ("A move is already running.").

- [ ] **Step 1: failing tests** (fake target, as `test_legacy.py` does):
  - `test_pending_lists_the_three_groups` — one agent per group plus a native agent with its copy done and a never-deployed project: only the three are listed, with the right groups and kinds.
  - `test_move_moves_a_container_agent_and_keeps_its_key` — after the run, the old `zla_` key answers `/agents/<slug>/v1/runs` natively, the runs and memories from `runs.db` are in Postgres, the container is removed, the outcome is `moved` with counts equal to the rows copied.
  - `test_move_keeps_the_deployed_build_not_the_latest` — a newer ready build exists; `deployed_build_id` is unchanged after the move.
  - `test_move_copies_a_failed_agents_history_and_keeps_its_key` — container exited, `deployed_status='failed'`.
  - `test_move_skips_a_version_that_cant_run_inside_zerolag` — build files missing; outcome `skipped`, reason `CANT_RUN`, container untouched and still serving.
  - `test_an_agent_mid_deploy_is_skipped_busy` — a project id in `app.state.deploys`; outcome `skipped`, reason `BUSY`.
  - `test_unreadable_history_fails_and_the_container_keeps_serving`.
  - `test_copy_owed_agent_is_finished` (group B) and `test_undeployed_agent_volume_is_copied_and_it_stays_undeployed` (group C, `deployed_status` still `stopped`, `legacy_copied_at` set) and `test_undeployed_agent_without_a_volume_is_nothing`.
  - `test_running_move_twice_copies_nothing_twice` — second run's `pending` is empty; row counts unchanged.
  - `test_a_second_move_run_is_refused_while_one_runs`.
  - `test_move_one_agent_moves_only_that_agent` and `test_move_one_refuses_an_agent_not_pending`.
  - `test_a_run_cut_short_by_a_restart_is_marked_and_the_next_run_finishes` — a `running` run row at startup becomes `interrupted`; a new run moves the remaining agents.
  - tasks (`tests/agents/task/test_migrate_tasks.py`): `test_move_drains_then_moves_a_task_agent` (a running task in tasks.db finishes during the drain; new task starts get 503 during the drain; after the move the finished task is readable with its events and its webhook secret still verifies a signature); `test_a_task_still_running_at_the_deadline_ends_interrupted` (MOVE_WAIT_S patched small).
  Run `uv run pytest tests/agents/test_migrate.py tests/agents/task/test_migrate_tasks.py -q` → FAIL.
- [ ] **Step 2:** Implement `agents/migrate.py` and the startup hook. Run the tests → PASS. Also run `tests/agents/test_legacy.py tests/agents/task/test_legacy.py tests/test_runtime_deploy.py -q` → PASS (nothing in the redeploy path changed).
- [ ] **Step 3:** Commit `feat(agents): move every agent still in a container into Zerolag`.

### Task 4: Tidy

**Files:**
- Modify: `services/zerolag/zerolag/agents/migrate.py`
- Test: `services/zerolag/tests/agents/test_migrate.py`

**Interfaces:**
- Consumes: `target.remove_data_volume`, `target.preview_volumes`, `target.remove_volume` (preview volumes), `target.remove_image(images.image_tag(slug, build_id))` for every build of the project, `target.remove_orphans("deployed", keep=<names of container-served agents>)`.
- Produces: `async def start_tidy(app, user_id: str) -> str` (an `AgentMoveRun(kind="tidy")`, same one-at-a-time rule); one `AgentMove(group="tidy")` per agent whose move is complete (`legacy_copied_at IS NOT NULL` and `deployed_container` native or NULL) and that still has a volume or an image, outcome `tidied` with `counts={"volumes": n, "images": n}`. Try volumes and orphan containers are counted on the run: `AgentMoveRun.counts = {"try_volumes": n, "orphan_containers": n}`.
- Never touches an agent in group A (still on its container).

- [ ] **Step 1: failing tests:** `test_tidy_removes_a_moved_agents_volume_and_images`, `test_tidy_leaves_an_agent_whose_move_is_not_complete`, `test_tidy_never_removes_a_volume_labelled_for_another_project` (the agent's row is `failed` with "Its old storage belongs to another agent, so it was left alone."), `test_tidy_removes_try_volumes`, `test_tidy_twice_removes_nothing_more`. Run → FAIL.
- [ ] **Step 2:** Implement. Run → PASS.
- [ ] **Step 3:** Commit `feat(agents): tidy moved agents' old volumes, images and Try volumes`.

### Task 5: Admin routes and the read-only command

**Files:**
- Create: `services/zerolag/zerolag/agents/migrate_routes.py`
- Modify: `services/zerolag/zerolag/app.py` (include router), `services/zerolag/zerolag/agents/migrate.py` (`__main__`)
- Test: `services/zerolag/tests/agents/test_migrate_routes.py`

**Interfaces:**
- `router = APIRouter(prefix="/api/admin/agent-moves", dependencies=[Depends(require_json), Depends(require_admin)])` (same guards as `accounts/admin_routes.py`).
- `GET /api/admin/agent-moves` → `{"pending": [{"projectId", "name", "slug", "group"}], "run": {"id", "kind", "status", "startedAt", "finishedAt", "counts"} | null, "moves": [{"projectId", "name", "group", "outcome", "reason", "counts", "finishedAt"}]}` — the latest run of each kind's rows (`moves` of the latest run). `docker` field: `true` when the target can reach Docker (`not isinstance(target, Unavailable)`), so the page can say "This copy of Zerolag can't reach Docker; nothing can be moved from here."
- `POST /api/admin/agent-moves/move` body `{}` or `{"projectId"}` (move one agent first) → 202 `{"runId"}`; 404 "That agent has nothing to move." for a projectId not pending; 409 `RUNNING`; 409 with "Agents need ZEROLAG_SECRET_KEY set." when the key is missing (reuse `check_secret_key`'s sentence).
- `POST /api/admin/agent-moves/tidy` → 202 `{"runId"}`; 409 `RUNNING`; 409 "Move every agent first, then tidy." when group A agents remain **and** the request has no `{"partial": true}`.
- `python -m zerolag.agents.migrate` prints the pending list and the latest run's rows from the database, and exits 1 when group A agents remain (so a release script can check it before plan 3b).

- [ ] **Step 1: failing tests:** non-admin 403 on all three; GET shape on an empty database; POST move 202 then GET shows the run and rows; 409 while running; tidy 409 while group A remains, 202 with partial; `test_migrate_main_exits_1_while_container_agents_remain`; commit-before-response holds (the existing `test_commit_before_response.py` scans routers — make sure the new router is covered). Run → FAIL.
- [ ] **Step 2:** Implement. Run → PASS.
- [ ] **Step 3:** Commit `feat(admin): move agents into Zerolag and tidy from the admin API`.

### Task 6: Studio admin section

**Files:**
- Create: `apps/studio/components/studio/admin/agent-moves.tsx`
- Modify: `apps/studio/app/(studio)/settings/admin/page.tsx`, the admin API client in `apps/studio/lib/` (follow where `/api/admin/invites` calls live)
- Test: `apps/studio/tests/agent-moves.test.tsx`

Read `apps/studio/AGENTS.md` first. Section title "Move agents into Zerolag". Copy:
- Intro: "Agents made before Zerolag ran them itself still live in their own containers. Moving one keeps its address, key and history; tasks it is running get up to five minutes to finish."
- Pending list (name, "Container" / "History to copy" / "Old storage"), a **Move** button per row (move one first and check it) and **Move all** (both disabled while a run is running, or `docker` is false with the sentence from Task 5).
- Report table per agent: name, outcome ("Moved", "Skipped", "Failed", "Nothing to move", "Tidied"), reason, counts ("12 runs, 3 memories, 1 task").
- **Tidy** button, enabled only when nothing is pending: "Remove old storage" with the confirm text "This deletes the moved agents' old volumes and images and leftover Try storage. Their history is already inside Zerolag. This can't be undone." The confirm uses the Studio's existing in-page confirm dialog, never `window.confirm`.
- Polls GET every 3 s while a run is `running`.

- [ ] **Step 1:** Tests: renders pending and the report; Move all posts and starts polling; Tidy disabled while pending; confirm required for Tidy; docker false shows the sentence and disables Move all. Also: a row's Move posts its projectId. Run `cd apps/studio && npm test -- agent-moves` → FAIL.
- [ ] **Step 2:** Implement. Run the test, `npm run -s lint`, `npm run -s typecheck` → PASS.
- [ ] **Step 3:** Commit `feat(studio): admin section to move agents into Zerolag`.

### Task 7: Docs, full check, live check

**Files:**
- Modify: `docs/deploy-coolify.md` (a "Moving agents into Zerolag (once)" section: deploy this release, open Settings → Admin → Move agents into Zerolag, Move all, read the report, run the release check `uv run python -m zerolag.agents.release_check` inside the API container, then Tidy; `python -m zerolag.agents.migrate` must exit 0 before plan 3b's release), `CLAUDE.md` (repo map: `agents/migrate.py`), `docs/guide.md` where it describes moving on redeploy.

- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** Full check: `scripts/check` with service tests at `-n 4` (testdb up, Node 24 for the Studio half). Expected: all green; record counts.
- [ ] **Step 3: Live check.** A side compose project (own Postgres and ports, **no Docker socket**): the admin page shows "can't reach Docker", Move all is disabled, GET lists pending agents seeded with SQL (a `zl-deployed-…` `deployed_container`), and `python -m zerolag.agents.migrate` inside the side API exits 1 listing them. A real-Docker move is **not** run locally: no local stack may be given the socket safely. The first real move is production, run by the owner from the admin page after deploying: **one** chat agent first (check its runs, memory and key from outside), then one task agent, then Move all; the report is read and the release check run before Tidy.
- [ ] **Step 4:** Commit `docs: moving agents into Zerolag once, before Docker goes`.
