# Level 10 plan 2a — Using shared AI employees: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Priya shares an AI employee with her department or the whole organisation. Rahul finds it under "Shared with me" and uses it on his own apps, with his own memory, approvals, chat, routines and cost. His feedback reaches Priya without his private data. Her releases reach him. A colleague without a share still reaches nothing.

**Architecture:**
- A `shares` table, and `orgs/access.py` (`can`, `visible_ids`) as the only place that decides.
- An employee run gets two identities:
  - the **person** (`job.owner_id`): apps, memory, approvals, threads and cost;
  - the **agent owner** (`Project.owner_id`): plan, versions, the agent's own knowledge, pinned skills and feedback inbox.
- Every lookup of the form `Employee.owner_id == ctx.owner_id` that should mean "the agent" moves to one resolver.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (Node 24 at `/opt/homebrew/opt/node@24/bin`), vitest (node-only, `tests/**`).

**Spec:** `docs/superpowers/specs/2026-12-18-level10-organisations-design.md` (approved 2026-12-18). The relevant sections are "Sharing: the general rule", "Agents and AI employees", "Skills" and "How it fits together".

**Code map (read the sections your task names):** `docs/superpowers/notes/2026-12-19-level10-plan2-code-map.md`. Section numbers below refer to it.

**Split.** Plan 2 is split in two.
- **2a (this plan):** shares, using shared AI employees, teams through a shared lead, skills used through the agent, redacted feedback, and the Studio.
- **2b:** co-editors (collaborators move over; builder turns paid by the co-editor; helper mode and the helper allowance retire), copying, sharing skills in the library, shared chat/io agents on the Try page, and personal tokens reaching shared things.

In 2a, existing collaborators and helper mode keep working unchanged.

## Global Constraints

- Branch `feat/l10-plan2` from main `6ca52a46`. Task 1's migration is `0065` (down_revision `0064`); each later task that changes the schema adds the next number (0066, 0067, …) and moves the head and range in `tests/test_migrations.py`.
- `can`/`visible_ids` in `services/zerolag/zerolag/orgs/access.py` is the only place access is decided. Route and runtime code call it and never re-implement share rules.
- **Who a share can reach:** only people in the **same organisation as the owner**.
  - Audience `organisation` (and the Everyone department) means every member of that organisation.
  - Audience `department` means members of that department.
  - A person who leaves or is removed loses shared access at once. Membership is read on every check, never cached.
- **Levels:** `use` and `edit` exist in the table. 2a creates and honours only `use`; `edit` arrives in 2b. Only the owner creates or withdraws a share. An org admin may also withdraw any share made to their organisation or one of its departments.
- **A shared employee used by Rahul runs with:**
  - `job.owner_id = Rahul`, so connections, memory, approvals, standing permissions, slots, usage and caps are Rahul's;
  - the agent's plan, current version, `agent_app_permissions`, its own knowledge base (through the agent only) and pinned skills from the **agent owner**.
- Rahul never sees Priya's threads, runs, approvals, memory, connections or feedback items, and Priya never sees Rahul's. The exception is redacted feedback (Task 6).
- Withdrawing a share refuses new jobs at once. Running jobs finish (spec: "Work already running finishes"). Changed in the final review (2026-12-19): running and waiting jobs stop too, their cards expire (`jobs.stop_jobs_out_of_reach`).
- Outside access (REST/MCP/A2A, use tokens, `employee_tasks`) stays owner-only and runs as the owner. Personal tokens are unchanged in 2a.
- **Shared users' routines start off.** Rahul turns each one on for himself, so nothing runs on his accounts without his choice. Owner rows are unchanged.
- Studio copy (verbatim):
  - Share dialog choice labels: `Only you`, `Everyone in <organisation name>`, `<department name>`.
  - Level line: `They can use it on their own apps. Only you can change it.`
  - Shared employee banner: `Shared by <owner email>. It works in your apps, with your approvals and your memory.`
  - Routine toggle: `Run this for me`.
  - Redacted feedback note in the owner's inbox: `From someone using your shared AI employee. Their messages and app data stay private.`
  - Withdrawn: `This AI employee isn't shared with you any more.` (409 when starting a job; banner in Studio.)
- Errors are plain sentences, writes are committed before the response, and the copy follows `CLAUDE.md` naming ("AI employee", "Delegate", never "team" for departments).
- Commits: Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Rahul's run touches Priya's things.** With a use share, every app call, memory read or write, approval, standing permission and usage row for Rahul's job carries `owner_id = Rahul`. Priya's connections are never looked up. (Task 3 test: Priya has a connected Gmail, Rahul has none, and Rahul's run is refused for lack of *his* connection.)
2. **A colleague without a share, or a former member.** They get 404 on every route and `start_job` refuses, including right after the share is withdrawn or the person leaves the organisation. (Task 2 tests and Task 8 sweep.)
3. **Feedback leaks.** Rahul's rating stores no input, history, output, recorded app results or memory, and nothing derived from them (the sorter, cases and improver get nothing to read). (Task 6.)
4. **Team members reached outside the team.** Rahul can run Priya's members only through her shared lead's Can ask list, never directly and never through his own Delegate. (Task 5.)
5. **Routines running on Rahul's accounts without his choice, or Rahul's routine state overwriting Priya's.** (Task 4.)

---

### Task 1: Shares table and the access module

**Files:**
- Create: `services/zerolag/zerolag/orgs/shares.py` (service)
- Modify: `services/zerolag/zerolag/orgs/models.py`, `services/zerolag/zerolag/orgs/access.py`
- Create: `services/zerolag/migrations/versions/0065_shares.py`; modify `tests/test_migrations.py`
- Test: `services/zerolag/tests/test_orgs_shares.py`

**Interfaces:**
- Produces:
  - `Share(id "shr_…", kind 'agent'|'skill', thing_id, owner_id, audience_kind 'organisation'|'department', audience_id, level 'use'|'edit', created_by, created_at)`. Unique on `(kind, thing_id, audience_kind, audience_id)`. Deleting the user who owns it cascades.
  - `async def share(db, by: User, kind, thing_id, audience_kind, audience_id, level="use") -> Share`. `by` must own the thing; for kind 'agent', `Project.owner_id == by.id` and kind 'agent'. The audience must be `by`'s own organisation or one of its departments; otherwise 404 `Not found`. Sharing to Everyone is stored as audience `organisation`. A repeat call updates the level.
  - `async def withdraw(db, by: User, share_id) -> None`: owner, or an org admin of the audience's organisation. Anyone else gets 404.
  - `async def shares_of(db, kind, thing_id) -> list[Share]`.
  - In `access.py`:
    - `can(...)` also returns true when a share reaches the user at a level that covers the action. `use` covers `use`; `edit` covers `use` and `edit`; `manage` is owner only.
    - `async def visible_ids(db, user, kind) -> dict[str, Literal["use","edit"]]`: thing ids shared to the user (not owned), with their highest level.
    - `async def share_level(db, user, kind, owner_id, thing_id) -> Literal["owner","edit","use"] | None`.
- [ ] **Step 1: Failing tests:**
  - `test_org_share_reaches_member`
  - `test_department_share_reaches_only_its_members`
  - `test_share_never_reaches_other_org`, even if their department has the same name
  - `test_leaving_org_drops_access_immediately`
  - `test_withdraw_by_owner_and_by_org_admin_not_by_member`
  - `test_only_owner_can_share`
  - `test_use_does_not_grant_edit_or_manage`
  - `test_visible_ids_excludes_owned`
  - `test_collaborator_rule_unchanged`
- [ ] **Step 2:** Run `cd services/zerolag && uv run pytest tests/test_orgs_shares.py tests/test_orgs_access.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the models, migration 0065, the service and the access changes.
- [ ] **Step 4:** Same command, plus `tests/test_migrations.py`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(orgs): shares, and one access check that reads them`.

### Task 2: Run identity — the person and the agent owner

**Files:**
- Create: `services/zerolag/zerolag/employees/who.py`
- Modify: the owner-equality sites in code map §3:
  - `assistant/runtime.py` `start_job`;
  - `employees/spec.py:99`;
  - `employees/tools.py` `_writable_bases`;
  - `knowledge/tool.py` `project_id_for`;
  - `connections/tools.py` `_agent_may_use`.
- Test: `services/zerolag/tests/test_shared_employee_runs.py`

**Interfaces:**
- Produces, in `employees/who.py`:
  - `async def employee_for(db, person: User | str, project_id) -> tuple[Employee, Literal["owner","use","edit"]]`. It finds the Employee by `project_id` and decides with `can(…, "use", …)`. Without access it raises `LookupError`, which surfaces as the existing NO_EMPLOYEE refusal. A share withdrawn after a previous job raises `SharedAway`, which `start_job` maps to 409 `This AI employee isn't shared with you any more.`
  - `async def agent_owner_id(db, project_id) -> str`.
- `start_job(owner_id=person, agent_id=project)` accepts a person with a use share. The thread must belong to the person.
- `project_id_for` and `_agent_may_use` resolve the agent by id plus `can(use)`, not by `Project.owner_id == owner_id`.
- `employees/spec.build` reads the plan and current version by project. The agent's own knowledge is searchable through the agent.
- `_writable_bases` returns the agent's own knowledge base only when person == owner. Rahul's runs never write to Priya's knowledge base *(ruling: writing to a shared wiki is plan 3)*.
- [ ] **Step 1: Failing tests:**
  - `test_person_runs_shared_employee_as_themselves`: `job.owner_id` is Rahul; the model token's owner is Rahul.
  - `test_run_uses_persons_connection_not_owners`: Priya has Gmail and Rahul doesn't. The app call is refused with today's "connect it first" sentence and is never served from Priya's connection.
  - `test_agent_app_permissions_come_from_agent`.
  - `test_agent_knowledge_readable_not_writable_for_user`.
  - `test_withdrawn_share_refuses_new_job_409`.
  - `test_running_job_finishes_after_withdraw`.
  - `test_no_share_is_no_employee`.
  - `test_usage_rows_charged_to_person`.
- [ ] **Step 2:** Run `uv run pytest tests/test_shared_employee_runs.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement, keeping owner behaviour byte-for-byte. The existing employee test files must stay green: `test_employees*.py`, `test_employee_*.py`, `test_assistant_*.py` and `test_connections_tools.py`.
- [ ] **Step 4:** Run the new file plus those existing files. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(employees): a shared AI employee runs as the person using it`.

### Task 3: The person's own chat, approvals, permissions and memory

**Files:**
- Modify:
  - `employees/routes.py` (list, `_employee`, chat thread, new conversation);
  - `assistant/models.py` plus migration `0065`, by adding a revision to the same file before the branch merges (if Task 1 already committed 0065, add `0066`);
  - `connections/approval_routes.py` (agent names, `_own_agent`, permissions listing);
  - `memory/routes.py` (agent names);
  - `memory/store.py`, `memory/tools.py` and `memory/history.py`, where helper-thread exclusions must not hit use threads.
- Test: `services/zerolag/tests/test_shared_employee_routes.py`

**Interfaces:**
- The employee chat thread is unique per `(agent_id, owner_id)` among plain chat threads. That replaces the unique-per-`agent_id` index (`uq_assistant_threads_employee_chat`). `employees.chat_thread_id` stays the owner's thread; a person's thread is found by query and created on first open.
- These routes work for a person with use access, scoped to that person:
  - `GET /api/employees/{project_id}`, which returns `{…, access: "owner"|"use", owner_email}`. For "use" it shows the person's own thread, routines (Task 4) and runs, never the owner's.
  - `GET` and `POST` on the chat-thread and new-conversation routes.
- Owner-only employee routes give the person 404. Those are pause/resume, outside access, routines settings and helper-threads.
- `GET /api/employees` (list) stays owner-only. The Studio shared list comes from Task 7's route.
- Approvals, standing permissions and auto-limit already key on `owner_id`. Their routes must name and accept shared projects the person has use access to, through `can`.
- [ ] **Step 1: Failing tests:**
  - `test_each_person_gets_own_chat_thread`
  - `test_person_cannot_read_owners_thread_or_runs`
  - `test_owner_cannot_read_persons_thread`
  - `test_approvals_for_shared_employee_go_to_person`
  - `test_standing_permission_is_per_person`
  - `test_memory_written_in_persons_run_belongs_to_person`
  - `test_owner_only_routes_404_for_user`
- [ ] **Step 2:** Run `uv run pytest tests/test_shared_employee_routes.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the new file, plus `test_approvals_routes.py`, `test_memory*.py` and the employee tests. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(employees): your own chat, approvals and memory with a shared AI employee`.

### Task 4: Routines per person

**Files:**
- Modify:
  - `employees/models.py`: new table `employee_routine_people(routine_id, owner_id, enabled, cursor_json, next_run_at, last_run_at, last_status, last_error, thread_id)`, with primary key `(routine_id, owner_id)`, in the next migration;
  - `employees/routines.py` (tick, `_start`, `_poll_identity`, `_reconnected`);
  - `employees/routes.py` (a person's routine list and toggle).
- Test: `services/zerolag/tests/test_shared_routines.py`

**Interfaces:**
- The owner's routine state stays on `employee_routines` rows, unchanged.
- A person with use access gets rows in `employee_routine_people`, which start with `enabled = false`.
- `PUT /api/employees/{project_id}/routines/{key}/me` `{enabled}` turns a routine on or off for the caller.
- The tick runs enabled person rows as that person: their token, their Gmail connection for polls, their thread. It stops them if access is gone.
- [ ] **Step 1: Failing tests:**
  - `test_user_routines_start_off`
  - `test_enabled_user_routine_runs_as_user_with_own_cursor`: the owner's cursor is untouched.
  - `test_withdrawn_share_stops_user_routines`
  - `test_owner_routines_unchanged`
- [ ] **Step 2:** Run `uv run pytest tests/test_shared_routines.py tests/test_employee_routines.py -v`. Expected: FAIL (new tests).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Same command. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(employees): routines you turn on for yourself`.

### Task 5: Teams through a shared lead, and skills through the agent

**Files:**
- Modify:
  - `handoffs/members.py` (`members_for`, `_member_of`);
  - `handoffs/tools.py` (`run`, ask tools);
  - `handoffs/to_employee.py`, `handoffs/to_agent.py`;
  - `skills/tools.py` (`for_agent` resolves pinned skills by the agent owner);
  - `skills/library.py` (resolver with an explicit owner).
- Test: `services/zerolag/tests/test_shared_team_and_skills.py`

**Interfaces:**
- When Rahul's job runs Priya's lead, members come from the **lead's** Can ask list and are resolved against the **lead owner's** projects. Member jobs and calls start as Rahul: his connections, memory and cost.
- A member is startable by Rahul only as a hand-off from a job whose agent is that lead. `start_job` accepts this case and nothing wider. Rahul's own Delegate can't list or ask Priya's members.
- Pinned skills on a shared agent resolve in the agent owner's library. They're usable in the run but not listed in Rahul's `/api/skills`.
- [ ] **Step 1: Failing tests:**
  - `test_shared_lead_hands_off_to_member_as_user`
  - `test_member_not_startable_directly_by_user`
  - `test_users_delegate_cannot_ask_owners_members`
  - `test_pinned_owner_skill_loads_in_users_run`
  - `test_owner_skill_not_in_users_library`
- [ ] **Step 2:** Run `uv run pytest tests/test_shared_team_and_skills.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the new file, plus `tests/test_handoffs_*.py` and the skills tests. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(teams,skills): shared leads reach their members, and pinned skills work for whoever uses the agent`.

### Task 6: Feedback from users reaches the owner without their data

**Files:**
- Modify:
  - `feedback/models.py` (`rater_id`, nullable, plus source value `user`, in the next migration);
  - `feedback/routes.py` (`rate_run`, `_shown`, `_item`);
  - `employees/feedback.py` (`read_job` takes `person_id`);
  - `feedback/sorter.py`, `employees/cases.py`, `improve/*` (handle items without content).
- Test: `services/zerolag/tests/test_shared_feedback.py`

**Interfaces:**
- When a person with use access rates a run of the shared employee, the item has:
  - `source = "user"` and `rater_id = person`;
  - sealed content of only `{correction, step: {tool, status, error}}`, where the step is the first failed step, or the last step if none failed;
  - no input, history, output, recorded data or routine.
- The owner's inbox lists these with the note copy from Global Constraints. The person sees only their own items.
- The sorter labels user items from the correction alone. "Make a test case" is unavailable for them: the route answers 409 `This feedback has no conversation to test with.` The improver ignores their missing fields.
- [ ] **Step 1: Failing tests:**
  - `test_user_rating_stores_no_private_data`: decrypt and assert the keys are exactly `{correction, step}`, and that no mail body from the run's tool results appears anywhere in the row.
  - `test_owner_sees_user_feedback_with_note_fields`
  - `test_user_sees_only_own_feedback`
  - `test_no_case_from_user_feedback_409`
  - `test_sorter_handles_user_item`
- [ ] **Step 2:** Run `uv run pytest tests/test_shared_feedback.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the new file, plus `tests/test_feedback*.py`, `tests/test_employee_feedback.py` and the improve tests. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(feedback): users' feedback reaches the owner without their data`.

### Task 7: Sharing API and Studio

**Files:**
- Create: `services/zerolag/zerolag/orgs/share_routes.py`; register it in `app.py`.
- Modify: `builder/routes.py` `/api/projects/shared` (add org shares; keep collaborator rows).
- Studio:
  - `components/studio/share-dialog.tsx`, `lib/data/sharing.ts`;
  - `app/(studio)/agents/page.tsx` and `components/studio/agent-row.tsx` (Shared with me);
  - the employee page (`components/studio/employee/*`, `lib/employees.ts` `loadEmployee`) for the use view: banner, own chat, routines with the `Run this for me` toggle, and no owner-only tabs.
- Test: `services/zerolag/tests/test_share_routes.py`, `apps/studio/tests/shared-employees.test.tsx`

**Interfaces:**
- Routes:
  - `GET /api/agents/{project_id}/shares` (owner) returns `{audiences: [{kind, id, name}], shares: [{id, audience_kind, audience_id, name, level}]}`;
  - `PUT /api/agents/{project_id}/shares` `{audience: "only_me" | "organisation" | {department_id}}` (owner) sets the one current audience for `use`, replacing earlier org/department shares *(builder's call: one audience at a time in 2a)*;
  - `DELETE /api/shares/{id}` (owner or org admin).
- `/api/projects/shared` returns each project shared with the caller: `{…, access: "use"|"collaborator", ownerEmail, isEmployee}`.
- The existing collaborator part of the dialog stays as is.
- [ ] **Step 1: Failing tests:**
  - Service: set audience org, then department, then only_me, round-tripping; a non-owner gets 404; `/api/projects/shared` includes the use share.
  - Studio (extracted logic): the dialog choices render with the exact copy; the shared employee view shows the banner and the toggle copy; the owner-only tabs are hidden for `use`; the withdrawn copy is shown when access is gone.
- [ ] **Step 2:** Run the focused tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the focused tests, then `scripts/check ui` (with Node 24). Expected: PASS.
- [ ] **Step 5:** Commit with `feat(studio): share an AI employee with your organisation or a department`.

### Task 8: Route sweep with shares, docs

**Files:**
- Modify: `services/zerolag/tests/test_route_sweep.py`, `docs/guide.md`, `docs/agent-builder-capability-levels.md`, `CLAUDE.md`
- Test: `test_route_sweep.py`

**Interfaces:**
- **Colleague with a use share:** for every parametrised route on A's shared employee, B gets 404 or 403 except an explicit `SHARED_USE_ALLOWED` set. That set holds the routes Task 3/4/6/7 open to users, each with a reason, and is asserted to contain only those. B's 200 responses must never contain A's thread ids, run ids, approval ids or feedback item ids.
- The colleague-without-share sweep (plan 1) still passes.
- [ ] **Step 1:** Write the sweep. Expected: FAIL until `SHARED_USE_ALLOWED` is filled, then PASS.
- [ ] **Step 2:** Docs:
  - guide: a "Sharing an AI employee" section;
  - levels doc: plan 2a status;
  - CLAUDE.md: the Levels line.
- [ ] **Step 3:** Commit with `test(orgs): sweep shared use; docs: plan 2a`. The controller runs the full `scripts/check`.

## Rulings made while writing this plan

- **Split plan 2 into 2a and 2b.** The code map shows that running as the person touches about 20 owner-equality sites; one plan would be too large to review well. Cost if wrong: one extra merge.
- **Shared users' routines start off.** Spec silent; privacy default. Cost: Rahul has to turn on the routines he wants.
- **One audience at a time in the 2a share dialog.** Several audiences can come later; the table already allows them.
- **Rahul's runs never write to the agent's own knowledge base.** Shared writing belongs to wikis (plan 3).
- **Collaborators and helper mode are unchanged in 2a.** They retire in 2b when co-editors arrive.
