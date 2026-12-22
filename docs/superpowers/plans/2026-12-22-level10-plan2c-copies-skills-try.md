# Level 10 plan 2c — Copies, sharing skills, and the Try page for shared agents: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plan 2c has three parts:
- Rahul can **copy** an agent or AI employee shared with him into his own account.
- People can **share skills** from their library with their organisation, a department or a co-editor, and use or edit them.
- Chat and io agents shared for use can be **tried on the Try page** as the person. Everyone gets their own test session, and the person pays for it.

It also closes two cost gaps left over from 2b.

**Architecture:**
- Copy builds a new project owned by the copier from the source's current plan. It re-resolves or strips anything that points into the source owner's account, then activates or builds it as a new agent.
- Shared skills join the person's library view through `visible_ids(person, "skill")`. A pin on a plan names the skill's owner when it isn't the agent owner's own skill.
- Preview sessions become per (project, person).
- The payer of a plan version is stored on the version, so follow-up work bills the person who started it.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Docker previews; Next.js Studio (Node 24), vitest (node-only).

**Spec:** `docs/superpowers/specs/2026-12-18-level10-organisations-design.md` (approved). The relevant sections are "Agents and AI employees" (Copy, Chat and io agents) and "Skills".

**Code map:** `docs/superpowers/notes/2026-12-21-level10-plan2b-code-map.md`, sections 2 (copy), 3 (skills) and 4 (Try page). Also the plan 2b ledger rulings carried here (Global Constraints).

**Parallel work.** Plan 3 (wikis) may run in another session. Stay out of `services/knowledge|ontology` and the knowledge routes, except the agent knowledge lookup the brief names. Number migrations after main's head when merging, renumbering if plan 3 merged first.

## Global Constraints

- Branch `feat/l10-plan2c` from main `410d2102`. The first migration is `0073`, and the following ones take the next numbers.
- `orgs/access.py` is the only place access is decided.
- **Copy:**
  - Anyone with `use` or higher can copy. The copy belongs to the copier, as a new project with a fresh slug, keys and webhook secret.
  - It carries: title, the current plan (instructions, prompt, routines as definitions turned **off**, the apps the plan grants), pinned skills the copier can use (each one shared with them, a Zerolag starter, or their own), and test cases with source `build`.
  - It **never** carries: the builder transcript, feedback, saved cases from feedback, memory, approvals, standing permissions, connections, runs, versions history, autonomy settings, outside access, Can ask lists, team members, the agent's own knowledge documents, or company knowledge links.
  - Anything dropped is listed back to the copier in one message: `Copied. Not copied: <list>.` For example "its own documents", "the owner's knowledge", "2 skills not shared with you", "team members".
  - Copying a chat, io or task agent rebuilds it on the copier's account, and the copier pays. Copying an AI employee activates it for the copier.
  - The copier never sees the source owner's plan text before copying except through the copy itself. That's acceptable because a use share is consent to copy (spec: "Rahul can copy a shared agent").
- **Shared skills:**
  - The owner shares a skill like an agent: organisation, a department, or a person (`use` or `edit`). A `use` share lets the person see and use it in their library, Delegate and agents. An `edit` share also lets them change it, creating new versions; the owner keeps delete and sharing.
  - A pin on a plan stores `{name, version, owner_id?}`. `owner_id` is set when the skill isn't the agent owner's own. Resolution uses that owner's library when the agent owner (or the run's person, for Delegate) can currently `use` it. Otherwise the pin is skipped with today's "not available" handling.
  - Name clashes: the person's own skill wins in their library listing. Shared skills show with "by <owner email>".
  - A skill's sharing stops at once on withdraw. Agents pinning it skip it from the next run.
- **Try page for shared chat and io agents:**
  - A person with `use` or higher on a chat or io agent can open its Try page. Task agents stay owner and editor only.
  - Each person has their own preview session (container, token, memory) keyed (project, person). The token's owner is the person, so they pay. The person's caps apply.
  - At most one live session per person per project. The owner's and editors' sessions never stop each other's.
  - Sharing a chat or io agent for use is allowed once it has a built version. The PUT share route lifts the 2a "AI employees only" restriction for chat and io, while task agents stay refused with `Task agents can't be shared for use yet.`
- **Payer on versions (2b carry):**
  - `prd_versions.payer_id` and builds record who started them. Rebuild checks started later by the watcher, test writing after an editor approves an AI employee plan, a team build or a skills attach all bill that payer.
  - Automatic Level 8 work still bills the owner.
- Copy (verbatim):
  - Copy button: `Make a copy`.
  - Success: `Copied. Not copied: <list>.`, or `Copied.` when nothing was dropped.
  - Shared skill line: `Shared by <email>`.
  - Try banner for shared agents: `Your own test session. It runs on your account.`
- Errors are plain sentences, writes are committed before the response, and copy follows CLAUDE.md naming.
- Commits: Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A copy carries the owner's private things:** feedback, saved cases from real runs, transcript, own documents, knowledge links, memory, connections, other agents. (Task 1 test that inspects every copied row.)
2. **A shared skill reaches someone it wasn't shared with,** or still runs after withdraw. A pin must not let anyone read a skill's body through an agent they can merely use. (Task 2.)
3. **Preview sessions:** one person's session stopping, reading or billing another's; a use-share person trying a task agent. (Task 3.)
4. **Payer:** follow-up work billing the wrong person. (Task 4.)
5. **A copy's routines or app grants acting** before the copier turns them on and connects their own apps. (Task 1.)

---

### Task 1: Make a copy

**Files:**
- Create: `services/zerolag/zerolag/sharing/copy.py`, with the route `POST /api/agents/{id}/copy`.
- Modify: `builder/routes.py` or `sharing/routes.py` to register the route, plus `employees/identity.py` (activate for the copier), `generate/build.py` (start a build for the copier) and `versions/cases.py` (copy only `build`-source cases).
- Test: `tests/test_copy_agent.py`.

**Interfaces:**
- `async def copy_agent(app, db, person: User, project_id) -> tuple[Project, list[str]]` returns the new project and the list of things not copied.
- The route returns `{id, notCopied: [...]}` with 201. Without `use` access it returns 404.

- [ ] **Step 1: Failing tests:**
  - `test_copy_belongs_to_copier_with_fresh_identity`
  - `test_copy_never_carries_owner_private_things`: seed every never-carried kind on the source, then assert none exists on the copy.
  - `test_copy_lists_what_was_dropped`
  - `test_copied_employee_routines_off_and_apps_not_granted_until_connected`
  - `test_copy_of_chat_agent_builds_on_copier_account`
  - `test_no_access_404`
  - `test_pinned_skill_kept_only_if_copier_can_use_it`
- [ ] **Step 2:** RED, implement, then GREEN on the focused files plus `test_employees*.py`, `test_generate_*.py` and `test_route_sweep.py` (add the isolation case).
- [ ] **Step 3:** Commit with `feat(sharing): make your own copy of a shared agent`.

### Task 2: Sharing skills in the library

**Files:**
- Modify: `orgs/share_routes.py` to add skill share routes:
  - `GET/PUT /api/skills/{name}/shares` (owner) for org or department, `use` or `edit`;
  - `POST/DELETE /api/skills/{name}/coeditors` for person edit shares.
- Modify `skills/library.py`:
  - `visible` becomes own + starters + shared, with an owner label;
  - `get`/`resolve` take an `owner_id` for shared skills.
- Modify `skills/routes.py`:
  - list and get include shared skills;
  - PUT edit is allowed at `edit`;
  - delete, share and rename stay owner-only.
- Modify `skills/tools.py`: `for_agent` resolves `owner_id` pins with a `can(use)` re-check; `for_delegate` includes shared skills by prefs.
- Modify `skills/attach.py` and `builder/tools.py`: `_skill_refusal` and `SkillRef` gain `owner_id`.
- Modify `public_api/routes_skills.py` and `/mcp` so tokens see shared skills at the person's level.
- Migration: none needed if `SkillRef` lives in the plan JSON. Otherwise add the next number.
- Test: `tests/test_shared_skills.py`.

- [ ] **Step 1: Failing tests:**
  - `test_shared_skill_listed_with_owner`
  - `test_use_share_cannot_edit_edit_share_can`
  - `test_owner_only_delete_and_share`
  - `test_pin_resolves_in_owner_library_while_shared`
  - `test_withdraw_stops_next_run`
  - `test_use_of_agent_never_exposes_pinned_shared_skill_body_via_skills_api`
  - `test_delegate_uses_shared_skill_when_enabled`
  - `test_token_sees_shared_skills_at_level`
- [ ] **Step 2:** RED, implement, then GREEN on the focused files plus the skills tests, `test_route_sweep.py` and `test_public_api_*`.
- [ ] **Step 3:** Commit with `feat(skills): share skills with your organisation, a department or a co-editor`.

### Task 3: The Try page for shared chat and io agents

**Files:**
- Modify `runtime/preview.py`:
  - sessions are keyed (project, person) in `app.state`;
  - container name, volume and `AGENT_API_KEY` are per session;
  - `_start_locked` issues the token for the person;
  - add a `Usable` dependency for chat and io (task stays edit);
  - the reaper and `_stop_locked` work per session;
  - the `AgentRuntime.preview_*` single columns are replaced with a small table `preview_sessions(project_id, person_id, container, started_at, last_used_at)` in the next migration.
- Modify `knowledge/tool.py` `project_id_for`: resolve runtime → project, then `reaches(person, project)` (the 2b map blocker).
- Modify `orgs/share_routes.py`: allow chat and io use shares once built; refuse task agents with the copy.
- Studio: the Try page and layout for use-share people on chat and io agents, with the banner copy.
- Test: `tests/test_shared_preview.py`, plus a Studio test.

- [ ] **Step 1: Failing tests:**
  - `test_use_share_person_gets_own_preview_paid_by_them`
  - `test_owner_and_editor_sessions_dont_stop_each_other`
  - `test_task_agent_refuses_use_share_preview`
  - `test_knowledge_search_from_person_preview_works`
  - `test_withdraw_stops_person_session`
  - `test_share_task_agent_for_use_refused`
- [ ] **Step 2:** RED, implement, then GREEN on the focused files plus `test_runtime_preview*.py`, `test_runtime_deploy.py`, `test_share_routes.py` and `test_route_sweep.py`, and run `scripts/check ui`.
- [ ] **Step 3:** Commit with `feat(runtime): your own test session of a shared chat or io agent`.

### Task 4: Payer on versions, and the 2b carries

**Files:**
- Next migration: add `payer_id` (nullable) to `prd_versions` and `builds`.
- Set it where a person starts them.
- Read it in:
  - `versions/rebuild_check.py`, for watcher starts;
  - `builder/routes.py:614`, for test writing after an editor approves an AI employee plan;
  - `teams/build.py`;
  - `skills/attach.py`.
- Also, from the 2b minors:
  - in `orgs/shares._share_with_person`, run `_end_collaboration` after the cap check;
  - a saved case created from an editor's token rating is labelled as the co-editor's.
- Test: `tests/test_payer_on_versions.py`.

- [ ] **Step 1: Failing tests:**
  - `test_watcher_rebuild_check_bills_version_payer`
  - `test_editor_employee_plan_test_writing_bills_editor`
  - `test_team_build_and_skills_attach_bill_starter`
  - `test_level8_still_bills_owner`
  - `test_cap_refusal_leaves_collaborator_row`
- [ ] **Step 2:** RED, implement, then GREEN on the focused files plus the rebuild check, pools, teams and `test_coeditor*.py`.
- [ ] **Step 3:** Commit with `fix(api): follow-up work bills whoever started it`.

### Task 5: Sweep and docs

- Extend `tests/test_route_sweep.py`:
  - copy, skill share and preview routes for a stranger, a colleague without a share, a use share and an editor;
  - no 2xx response leaks the owner's skill bodies, other agents or private data.
- Docs: `docs/guide.md` sections "Making a copy", "Sharing skills" and "Trying a shared agent"; the levels doc status; the `CLAUDE.md` Levels line.
- [ ] Commit with `test(orgs): sweep copies, shared skills and previews; docs: plan 2c`. The controller runs the full `scripts/check` under `caffeinate -i`.

## Rulings made while writing this plan

- **A use share allows copying** (spec). Copies drop everything private and list what was dropped.
- **A copy's routines start off,** and its apps need the copier's own connections.
- **Shared skill pins carry `owner_id`.** Name-only pins stay as they are for the agent owner's own skills.
- **Task agents can't be shared for use yet.** Their previews bring volumes and restarts per person.
- **Payer is stored on versions and builds,** closing 2b's carried billing gaps.
