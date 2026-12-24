# Agents inside Zerolag, plan 2: follow-ups for plan 3

Deferred findings from plan 2's task reviews and final review (2026-12-24), triaged LATER. Plan 3 picks these up.

## Deferred items

- Task 2: minor (deferred): ended_without_delivery / ended_batches_with_unfinished_items use IN/NOT IN subqueries across all agents (EXISTS later).
- Task 2: minor (deferred): cascade test checks only events/notes after delete_task_scope.
- Task 3: minor (deferred): right after an API restart, DBOS-resumed items run uncounted until the parent catches up (40-item cap briefly exceedable).
- Task 3: minor (deferred): if DBOS stops between workflow insert and start_workflow return, the row's workflow id is cleared while DBOS resumes it (uncounted until re-adopted; no double run).
- Task 3: minor (deferred): retries exhausted after the fork exists → release lets the fork run while the row points at old (cancel misses it until next start's recover). Fix: cancel new+resumed items best-effort before release.
- Task 4: minor (deferred): per-step context rebuild (cache later); empty tool key when no model token (clearer sentence later); AgentConfig.task typed Any.
- Task 5: minor (deferred): fallback warning should name the task; except Exception comment; brittle getsource test; _sync helper; native_agent ctx-before-hook comment.
- Task 6: minor (deferred): delivery_ctx duplicates task_ctx branches (drift risk); failed preparations write no delivery row; final review: confirm refused item events after a swept status:end surface no error.
- Task 7: minor (deferred): Try task agents have no webhook secret (as containers before).
- Task 7: minor (deferred): A2A card shows "1" instead of the template's "None" for a null plan_version (broken packages only).
- Flaky (final review): test_durable.py::test_a_retry_after_a_fork_that_half_finished_never_cuts_the_fork failed once under full-suite load (-n 4), passes alone 3/3 — timing-sensitive; harden or widen its waits.
- Task 7: minor (deferred): config.from_files non-task `output` non-mapping can raise AttributeError (pre-existing); cancel_items not re-run when changed=False.
- Task 8: minor (deferred): _Body has no cleanup if never closed; _uvicorn loop can spin on bind failure; test fixture imports noqa; weak `!= 429` assertion + chat-still-counted check; agents._http is private but used cross-module.
- Task 9: minor (deferred): resumed delivery at attempt 1 doesn't overwrite the copied attempt-1 500 row (audit only); failed stop delays interrupted endings; rotate fallback relies on callback order; container deploy path dead until plan 3.
- Task 10: minor (deferred): startup task cleanup runs before DBOS launch → DBOS may resume a deleted Try/check task's workflow (fails at first step, warning) — recover could cancel workflows without a task row; a step finishing after session end writes to a deleted row; container Try path kept behind task_preview_containers() for plan 3.
- Task 10: minor (deferred): _stop_locked removes session/router before cancelling tasks (cancel first); ROTATE consts under ProjectDeploy JSDoc; weak `in (200, 400)` assertion; no native collaborator-redaction test for task Try; Studio unit test checks constants only; recover could cancel orphaned workflows of deleted Try/check rows.
- Task 11: minor (deferred): agent-app exception aborts the whole check run (catch → STOPPED); kill case could pass if a task ends while restarting (treat as NO_RESTART); restart-landed and wait-bound assertions; RESTART_WAIT_S 120 s; raw exception text in StartFailed; stale test name test_build_uses_task_runner_for_task_plans.
- Task 12: minor (deferred): app.py comment mangled near restore_signals; test stop budget assertion weak.
- Task 13: minor (deferred, final review): DBOS logs ERROR "Awaited workflow …:item0 was cancelled" when a batch is cancelled — expected outcome, misleading log noise.
- Final: minor (deferred, plan 3): undeploy race — end_offline runs while deployed_status is still running, a POST /v1/tasks in that window can start then lose its token (flip status first or second pass); kept sealed webhook secret signs remaining retries with the new secret after a redeploy mid-retry (doc note or per-task signing).

## Final review recommendations

- The release check covers only saved tests (chat/io); task-workflow changes (RUNTIME_VERSION) are unguarded for task agents — add task cases or note it in CLAUDE.md.
- Deploy notes: migration 0086 is additive; a task-container redeploy refuses new tasks (503) for up to 300 s (MOVE_WAIT_S); Postgres max_connections must cover the API pool (40) + DBOS + the Assistant; Coolify must not overlap old and new API containers (stop_grace_period 45s).
- Run the release check against real agents at deploy.
