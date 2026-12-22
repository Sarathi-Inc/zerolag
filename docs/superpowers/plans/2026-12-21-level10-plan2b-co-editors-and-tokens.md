# Level 10 plan 2b — Co-editors and personal tokens: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Priya names colleagues as **co-editors** of an agent or AI employee. A co-editor changes it through the builder like the owner and pays for what they start; they never see Priya's other connections, knowledge, skills or agents, or her private run data. Personal tokens reach shared things at their person's level, never more.

**Architecture:**
- A new share audience `person` carries edit access to one named colleague, who must be in the same organisation.
- `AgentAccess` separates the **agent's data** (`scope`, which stays the owner's) from the **person acting and paying** (`person`).
- A new role, `editor`, passes the edit-level agent routes. Owner-only routes stay owner-only.
- Builder turns, builds and test runs started by an editor are charged to the editor. The builder's lists stay restricted, as they are for collaborators today.
- The personal token helpers (`outside/tokens.py`, `public_api/core.agent`) decide with `orgs/access.can` at the token's person's level.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (Node 24), vitest (node-only).

**Spec:** `docs/superpowers/specs/2026-12-18-level10-organisations-design.md` (approved). The relevant sections are "Sharing: the general rule" (edit = co-editors, named people), "Agents and AI employees" (co-editors, who pays), and "Personal tokens".

**Code map:** `docs/superpowers/notes/2026-12-21-level10-plan2b-code-map.md`. Section numbers below refer to it. The plan 2a map is in `docs/superpowers/notes/2026-12-19-level10-plan2-code-map.md`.

**Split.** Plan 2 is split in three.
- **2a** is merged.
- **2b (this plan):** co-editors and personal tokens.
- **2c:** copying, sharing skills in the library, and shared chat/io agents on the Try page.

**Parallel work.** Plan 3 (wikis and the filtered graph) may be running in another session on `feat/l10-plan3`.
- Stay out of `knowledge/`, `services/knowledge/` and `services/ontology/` except where a task here names a file.
- Number migrations after main's head at the time of merge, renumbering if plan 3 merged first.

## Global Constraints

- Branch `feat/l10-plan2b` from main `28baf5ef`. The first migration is `0069` (down_revision `0068`); later schema changes take the next numbers. Update `tests/test_migrations.py` each time.
- `orgs/access.py` (`can`, `visible_ids`, `share_level`) is the only place access is decided.
- **Co-editors** are shares with `audience_kind = 'person'`, `audience_id = <user id>` and `level = 'edit'`.
  - Only the owner adds or removes a co-editor.
  - A co-editor must be a member of the owner's organisation when added. They lose access at once if they leave, or the owner leaves (same reach rule as 2a).
  - An org admin may remove any person share to a member of their organisation.
  - At most **10** co-editors per agent.
- **Existing collaborators (owner, 2026-12-21):**
  - those in the owner's organisation become edit person shares;
  - those outside it keep today's collaborator access and helper mode, unchanged, until the owner removes them;
  - no new invite links can be created: `POST /api/projects/{id}/invite-links` returns 409 `Invite colleagues from your organisation as co-editors instead.`;
  - open, unused links stop working;
  - helper mode and the helper allowance stay only for those remaining outside collaborators.
- **What an editor can do:** everything a collaborator can on agent routes, plus putting an AI employee's plan or changes live (today the owner must).
  - Owner-only for everyone else: deploy and undeploy, shares and co-editors, autonomy settings, outside access (REST/MCP/A2A, keys, webhooks), Can ask lists, team build and retry, revert, delete, the owner's Usage, and the agent's activity runs (the owner's real runs and conversations).
- **What an editor pays for:** builder turns, builds, test-case runs and preview starts they start are charged to the editor's account and caps. Automatic work (the improver, Level 8 loops, routines) stays on the owner. The editor is never shown the owner's spend or limits.
- **What an editor never sees:**
  - the owner's connections, knowledge bases, skills or other agents beyond what the plan already uses (builder lists stay restricted as for collaborators: `collaborator=True` semantics);
  - the owner's account usage;
  - private content of runs they didn't rate themselves. Feedback items show full content only to the owner and to the editor who rated them; anyone else gets the 2a redacted form of correction and step.
- **An editor's feedback** counts as trusted, like the owner's (source `editor`). Changes an editor makes are recorded with actor `editor` and their email.
- **Personal tokens:**
  - a token's reach is its person's own agents plus agents shared with them, decided per call;
  - each `/v1` action needs both the token permission and the person's level: read or use needs use; build, change, tests, feedback and approving a plan need edit; deploy, admin, autonomy, Can ask and outside need owner;
  - "All agents" includes shared agents at call time; a token with an explicit list reaches only the agents listed;
  - a token never lists or names the sharing owner's other agents;
  - outside addresses stay owner-only.
- **Copy (verbatim):**
  - Share dialog section title: `Co-editors`.
  - Add field placeholder: `Colleague's email`.
  - Co-editor line: `Co-editors change it through the builder and pay for their own building and tests.`
  - Errors: not in your organisation → 422 `Only people in your organisation can be co-editors.`; too many → 409 `An agent can have up to 10 co-editors.`
  - Shared with me badge: `Can edit`.
- Errors are plain sentences; writes are committed before the response; copy follows CLAUDE.md naming.
- Commits: Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **An editor sees the owner's private things.** Builder lists, the transcript, the feedback inbox, saved cases, usage, activity, knowledge routes, or a token's agent list must never expose the owner's other connections, knowledge, skills or agents, or her private run content. (Task 2 and Task 3 tests, Task 6 sweep.)
2. **An editor's spend lands on the owner, or the owner's on the editor.** (Task 3: each spend path asserts the token owner.)
3. **A token reaches more than its person.** A use-level share must never allow a build or change through `/v1`; a token with an explicit list must never reach other shared agents; withdrawing a share must take effect on the next call. (Task 4.)
4. **Migration hurts existing collaborators.** In-org collaborators keep working as editors, outside ones keep helper mode, and nothing of theirs is lost. (Task 1 migration test.)
5. **An editor adds the owner's other AI employees to a team they control.** `check_team` must refuse any member the editor can't edit themselves. (Task 3.)

---

### Task 1: Person shares (co-editors) and migrating collaborators

**Files:**
- Modify: `orgs/models.py` (allow `person` in `ck_shares_audience_kind`), `orgs/shares.py` (person audience, the 10 cap, org-admin removal), `orgs/access.py` (`_reaching` person branch: `audience_id == user.id` and same organisation as the owner).
- Create: migration `0069_coeditors.py`.
  - Widen the check constraint.
  - For each `project_collaborators` row whose user is in the owner's organisation, insert an edit person share and delete the collaborator row.
  - Leave the other rows.
  - Mark unused `project_invite_links` as revoked (`revoked_at = now`).
- Modify: `sharing/service.py` and `sharing/routes.py` (create invite link → 409 with the exact copy).
- Test: `tests/test_coeditors.py`, `tests/test_migrations.py`.

**Interfaces:**
- `shares.share(db, by, "agent", project_id, "person", user_id, "edit")`: the person must be in `by`'s organisation (422 with the copy otherwise). There's a 409 at 10 co-editors. A repeat call is a no-op.
- `withdraw` also allows an org admin to remove a person share to a member of their organisation.
- `can(user, "edit", "agent", …)` is true for a person share. `visible_ids` returns level `edit`.
- [ ] **Step 1: Failing tests:**
  - `test_person_share_gives_edit_to_that_colleague_only`
  - `test_person_share_needs_same_org_422`
  - `test_ten_coeditors_max_409`
  - `test_coeditor_loses_access_on_leaving`
  - `test_org_admin_can_remove_a_coeditor`
  - `test_new_invite_links_refused_409`
  - `test_migration_moves_in_org_collaborators_keeps_outside_ones`: the outside collaborator still passes `agent_access` as collaborator; the in-org one has an edit share and no collaborator row; unused links are revoked.
- [ ] **Step 2:** RED, then implement, then GREEN (focused files plus `test_orgs_*`, `test_sharing*`, `test_migrations.py`).
- [ ] **Step 3:** Commit with `feat(orgs): co-editors are named colleagues with edit access; collaborators in your organisation move over`.

### Task 2: Editors on agent routes, and what they never see

**Files:**
- Modify: `sharing/access.py`.
  - `AgentAccess` gains `person: User`, equal to `user`.
  - `role` becomes `owner|editor|collaborator`.
  - `agent_access` admits an edit share as `editor`, with `scope = OwnerScope(owner)` for the agent's data.
  - `OwnerAgent` still means owner only.
  - `actor_of` returns `editor`.
- Modify the redactions in:
  - `builder/routes.py`: `agent_view` access `{role, ownerEmail}`; usage refuses editors with 404; transcript list scrubbing applies to editors as it does to collaborators;
  - `feedback/routes.py` and `feedback/store.py`: full content only for the owner and the item's own rater; source `editor`;
  - `runtime/activity.py`: owner-only;
  - knowledge agent routes: editors read the agent's own documents as collaborators do today, with no other knowledge.
- Audit every `Agent`-guarded route against the owner-only list in Global Constraints. Each route moved to `OwnerAgent` gets a test.
- Test: `tests/test_coeditor_access.py`.

**Interfaces:** `AgentAccess(scope, project, user, role, owner, person, personal_token_id)`. Helper mode is unchanged for `collaborator`.
- [ ] **Step 1: Failing tests:**
  - `test_editor_passes_agent_routes_use_share_does_not`
  - `test_editor_404_on_owner_only_routes`: deploy, shares, autonomy, outside, can-ask, team build, revert, usage, activity.
  - `test_editor_sees_redacted_feedback_except_own_ratings`
  - `test_editor_transcript_hides_owner_lists`
  - `test_editor_cannot_read_owner_usage_or_activity`
  - `test_outside_collaborator_unchanged`
- [ ] **Step 2:** RED, then implement, then GREEN (plus `test_sharing*`, `test_helper_*`, `test_feedback*`, `test_route_sweep.py`, `test_sharing_routes_open.py`).
- [ ] **Step 3:** Commit with `feat(sharing): co-editors work on the agent, never see the owner's private things`.

### Task 3: Editors pay for what they start, and build within limits

**Files:**
- Modify:
  - `builder/loop.py` and `builder/routes.py`: when the access is `editor`, the builder token is issued for the editor (`builder_client(app, db, person.id, …)` with no `actor_user_id`); cap message and timezone come from the editor; tools run with `collaborator=True` semantics;
  - `builder/tools.py`: `collaborator_refusal` lets an editor put plans live but keeps the restricted lists; `check_team` refuses any member the editor can't `edit`;
  - `builder/routes.py` approve: an editor may approve, while outside collaborators are still held for the owner;
  - `generate/build.py`, `generate/routes.py`, `versions/runs.py`, `runtime/preview.py` start: charge the person who started it, for editors;
  - `proxy/limits.py`: editor tokens use the editor's caps; the helper allowance is used only for `actor_user_id` (outside collaborators).
- Test: `tests/test_coeditor_spend.py`, `tests/test_coeditor_builder.py`.
- [ ] **Step 1: Failing tests:**
  - `test_editor_builder_turn_charged_to_editor`
  - `test_editor_build_and_case_run_charged_to_editor`
  - `test_improver_still_charged_to_owner`
  - `test_editor_never_sees_owner_limit_text`
  - `test_editor_lists_show_only_plan_things`
  - `test_editor_cannot_add_owners_other_agents_to_team`
  - `test_editor_can_put_employee_plan_live`
  - `test_outside_collaborator_still_held_for_owner`
- [ ] **Step 2:** RED, then implement, then GREEN (plus `test_builder_*`, `test_team_*`, `test_limits.py`, `test_helper_allowance.py`, `test_generate_*`, `test_case_runs.py`).
- [ ] **Step 3:** Commit with `feat(builder): co-editors build like the owner and pay for their own work`.

### Task 4: Personal tokens reach shared things at their person's level

**Files:**
- Modify:
  - `outside/tokens.py`: `reachable_projects` and `reachable` become own agents plus `visible_ids(person, "agent")` filtered by the token's `all_agents`/`project_ids`; `can_use` checks the level; `limited_reach` returns the explicit set, never "every agent of the owner";
  - `public_api/core.py` `agent(ctx, id, need: Literal["use","edit","owner"])` returns `AgentAccess` with the person's role;
  - the synthetic accesses in `routes_change.py`, `routes_admin.py`, `routes_build.py` and `routes_activity.py`, each with the level the plan's table assigns;
  - `outside/token_routes.py`: a token's explicit list may name shared agents.
- Leave alone: outside addresses (`token_use`, `intake`, `keys`, `runtime/proxy.py`), which stay owner-only.
- Test: `tests/test_token_shared_reach.py`.
- [ ] **Step 1: Failing tests:**
  - `test_all_agents_token_reaches_shared_at_level`
  - `test_use_share_token_cannot_build_or_change_403`
  - `test_edit_share_token_can_build`
  - `test_explicit_list_token_reaches_only_listed`
  - `test_withdrawn_share_drops_token_reach_next_call`
  - `test_token_never_lists_owners_other_agents`, through `/v1/agents` and builder list_agents in a token turn
  - `test_outside_addresses_stay_owner_only`
- [ ] **Step 2:** RED, then implement, then GREEN (plus `test_public_api_*`, `test_token_*`, `test_account_mcp.py`, `test_route_sweep.py`).
- [ ] **Step 3:** Commit with `feat(api): personal tokens reach shared agents at your level, never more`.

### Task 5: Studio

**Files:**
- `components/studio/share-dialog.tsx` and `lib/data/sharing.ts`:
  - a Co-editors section (owner): list, add by colleague's email, remove; copy from Global Constraints;
  - the invite-link UI is removed;
  - outside collaborators are listed as "Outside your organisation" with Remove.
- `agent-context.tsx`: `useRole()` returns owner|editor|collaborator|use.
- `agent-header.tsx`: editors see Leave and no Share or Deploy.
- Agent pages: deploy, learning and setup follow the role. Owner-only tabs are hidden for editors.
- `agents/page.tsx` and `agent-row.tsx`: Shared with me shows the `Can edit` badge.
- Settings → personal access: the "All agents" line reads `Your agents and the ones shared with you, at your level.`
- Test: `apps/studio/tests/coeditors.test.tsx`; update `sharing.test.tsx` and `helper-mode.test.tsx`.
- [ ] **Step 1:** Failing tests (extracted logic and exact copy). **Step 2:** Implement, then run focused vitest and `scripts/check ui` with Node 24. **Step 3:** Commit with `feat(studio): co-editors in the share dialog`.

### Task 6: Sweep and docs

**Files:** `tests/test_route_sweep.py` (editor sweep), docs (`docs/guide.md` "Co-editors" and "Personal tokens and shared agents" sections, the levels doc status, the `CLAUDE.md` Levels line).
- The editor sweep has B as an editor of A's agent.
  - Every parametrised route on A's agent answers per the owner-only list, with `EDITOR_ALLOWED` explicit and each entry given a reason.
  - No editor 2xx response contains A's other agents' ids, connection ids, knowledge base ids, other skills, or private content of A-rated feedback items.
  - A token-based variant covers the `/v1` routes.
- [ ] **Step 1:** Write the sweep, then the docs. If any route leaks, stop and report it rather than allow-listing it.
- [ ] **Step 2:** Commit with `test(orgs): sweep co-editors; docs: plan 2b`. The controller runs the full `scripts/check` under `caffeinate -i`.

## Rulings made while writing this plan

- **Plan 2 split into 2a, 2b and 2c.** 2b holds the two access changes, co-editors and tokens, which touch the same paths. Copy, skills library and the Try page go in 2c.
- **Outside collaborators kept with helper mode (owner, 2026-12-21).** Helper mode and the helper allowance stay only for them, so 2b doesn't drop those columns or tables.
- **An editor may put changes live.** The spec says "changes it like the owner". Deploy and sharing stay owner-only.
- **An editor's feedback is trusted.** Feedback content is limited to their own ratings plus the redacted form of the owner's, so co-editors never read the owner's mail.
- **Agent activity is owner-only.** For a chat or io agent it holds the agent's real users' conversations.
