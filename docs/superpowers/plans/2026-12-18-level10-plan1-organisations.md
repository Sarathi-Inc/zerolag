# Level 10 plan 1 — Organisations, members and the access check: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every person belongs to an organisation with members, roles and departments. Admins invite colleagues, and an invited person with an account moves in with their things. One access check guards owned things, and a sweep proves a colleague without a share reaches nothing. No sharing is visible yet.

**Architecture:** A new `zerolag/orgs/` package holds the models, the service rules, the routes and `access.py`. `owner_id` stays everywhere and still decides ownership. Membership only says which organisation a person is in, so moving a person moves their things with no data rewrite. A migration gives every existing user a one-person organisation. The Studio gets an Organisation page.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (Node 24 at `/opt/homebrew/opt/node@24/bin`), vitest.

**Spec:** `docs/superpowers/specs/2026-12-18-level10-organisations-design.md` (approved 2026-12-18). This plan covers its plan 1: organisations, members, invites, the default department, moving existing users, the access module and the route test.

## Global Constraints

- Plan 3 of build-from-your-AI-tool is merged (e91a69eb), so main's migration head is `0063`. Task 1 starts with `git merge main` to pick up anything newer. The migration is `0064`; if main's head has moved past `0063`, number it head+1 and record a ruling.
- "Zerolag" (capital Z) in user-facing text. The UI says **Organisation** and **Departments** (British spelling, as in the spec). Never "team", which is Level 9's agent teams.
- `users.is_admin` means the **Zerolag platform admin**. The organisation role is `org_members.role in ('admin','member')`. Code and UI never mix them up: the Studio calls the org role "Admin" only on the Organisation page.
- An org admin sees members and departments, never anyone's private work. No route in this plan returns another person's agents, memory, knowledge or connections.
- One organisation per person, enforced by a unique `org_members.user_id`. Tables allow more later.
- Every organisation has a default department named **Everyone**. It has no membership rows: every member is in it. It can't be renamed or removed.
- Errors are plain sentences (copy below). A request's writes are committed before its response (`tests/test_commit_before_response.py`).
- Commit messages follow Conventional Commits and end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

Exact copy (use verbatim):

| Case | Status | Detail |
|---|---|---|
| A member calls an admin-only route | 403 | `Only an organisation admin can do that.` |
| The last admin is demoted, removed or leaves | 409 | `Your organisation needs at least one admin. Make someone else an admin first.` |
| Invite someone already in this organisation | 409 | `They're already in your organisation.` |
| Accept while others are still in your current organisation | 409 | `You can't move to another organisation while others are still in yours. Remove them or ask them to leave first.` |
| Accept an expired or withdrawn invite | 410 | `That invite has expired. Ask for a new one.` |
| Duplicate department name in an organisation (case-insensitive) | 409 | `There's already a department with that name.` |
| Rename or remove Everyone | 409 | `Everyone always includes the whole organisation, so it can't be renamed or removed.` |

## Review Focus

1. **A colleague without a share reaches a colleague's private thing.** Every parametrised Studio route must return 404 to a member of the *same* organisation, not only to a stranger (Task 5's colleague sweep).
2. **Two admins demote each other at once, leaving zero admins.** The last-admin rule must hold under concurrent requests (row lock on the organisation; Task 2 test with `asyncio.gather`).
3. **Accepting an invite for the wrong email.** Accepting needs a signed-in user whose normalised email matches the invite (`normalize_email`); a different user gets 404 (Task 2).
4. **A person removed from an organisation loses their account or things.** Removal moves them to a fresh one-person organisation of their own; their owned rows are untouched (Task 2).
5. **Migration on a database with users but no organisations, run twice.** Backfill makes exactly one organisation per user and is a no-op on re-run (Task 1).

---

### Task 1: Models and migration 0064

**Files:**
- Create: `services/zerolag/zerolag/orgs/__init__.py`, `services/zerolag/zerolag/orgs/models.py`
- Create: `services/zerolag/migrations/versions/0064_organisations.py`
- Modify: `services/zerolag/migrations/env.py` (import the models, as other packages do)
- Modify: `services/zerolag/tests/test_migrations.py` (head `"0064"`, range `range(1, 65)`)
- Test: `services/zerolag/tests/test_orgs_models.py`

**Interfaces:**
- Produces tables and models:
  - `Organisation(id "org_…", name str, created_at)`.
  - `OrgMember(org_id, user_id unique, role 'admin'|'member', joined_at)`, primary key `(org_id, user_id)`.
  - `Department(id "dep_…", org_id, name, is_default bool, created_at)`. There's a unique index on `(org_id, lower(name))`, and a partial unique index giving one `is_default` per org.
  - `DepartmentMember(department_id, user_id)`, primary key on both.
  - `OrgInvite(id "oiv_…", org_id, email, role, invited_by, created_at, expires_at, accepted_at, revoked_at)`.
  - Cascades: on organisation delete, all of its rows go; on user delete, membership rows go.

- [ ] **Step 1:** `git merge main`. Confirm `alembic heads` shows `0063` (or rule per Global Constraints).
- [ ] **Step 2: Failing tests** in `test_orgs_models.py`:
  - `test_backfill_gives_each_user_one_org`: with two users inserted at revision 0063, after upgrade to 0064 each user has exactly one `OrgMember` with `role == "admin"`, in distinct organisations, each with one `Department(name="Everyone", is_default=True)`. Organisation names are `"My organisation"`.
  - `test_backfill_is_idempotent`: running the migration's backfill function twice leaves the same counts.
  - `test_one_org_per_person`: inserting a second `OrgMember` for the same user raises `IntegrityError`.
  - `test_department_names_unique_case_insensitive`: "Sales" and "sales" in one org raise `IntegrityError`, and are allowed in two orgs.
- [ ] **Step 3:** Run `cd services/zerolag && uv run pytest tests/test_orgs_models.py -v`. Expected: FAIL (no module `zerolag.orgs`).
- [ ] **Step 4:** Implement the models and migration `0064` (down_revision `0063`). The backfill inserts the organisation, the admin member and the Everyone department for each user without an `OrgMember`, and is idempotent. Update `test_migrations.py`.
- [ ] **Step 5:** Run `uv run pytest tests/test_orgs_models.py tests/test_migrations.py -v`. Expected: PASS.
- [ ] **Step 6:** Commit with `feat(orgs): organisations, members, departments and invites tables`.

### Task 2: Membership rules and invites

**Files:**
- Create: `services/zerolag/zerolag/orgs/service.py`
- Modify: `services/zerolag/zerolag/accounts/service.py` (`signup` creates the person's organisation in the same transaction)
- Test: `services/zerolag/tests/test_orgs_service.py`

**Interfaces:**
- Consumes: Task 1 models; `accounts.service.normalize_email`.
- Produces, in `zerolag/orgs/service.py`. Each function raises `OrgError(status: int, detail: str)` with the copy above, and the routes map it to `HTTPException`.
  - `async def create_personal_org(db, user: User) -> Organisation`: creates the organisation, admin membership and Everyone.
  - `async def membership(db, user_id: str) -> OrgMember`: always exists after signup or migration.
  - `async def invite(db, by: User, email: str, role: Literal["admin","member"]) -> OrgInvite`: admin only. It expires in **14 days**. Re-inviting the same email replaces the pending invite.
  - `async def pending_invites_for(db, user: User) -> list[OrgInvite]`: unexpired, unaccepted and unrevoked invites matching the user's normalised email.
  - `async def accept(db, user: User, invite_id: str) -> OrgMember`: the email must match, or 404 `Not found`. Expired or revoked → 410. If others are in the user's current org → 409. Otherwise the user joins with the invite's role, their old org is deleted (cascade), and the invite is marked accepted. The user's owned rows are untouched.
  - `async def decline(db, user: User, invite_id: str) -> None`.
  - `async def revoke_invite(db, by: User, invite_id: str) -> None`: admin only.
  - `async def set_role(db, by: User, user_id: str, role) -> OrgMember`: admin only, with the last-admin rule.
  - `async def remove_member(db, by: User, user_id: str) -> None`: admin only, with the last-admin rule. The removed person gets a fresh personal org via `create_personal_org`.
  - `async def leave(db, user: User) -> None`: same rules as removal, done by the user themselves. A user alone in their org gets 409 with the last-admin copy.
  - Every function that checks the admin count first locks the organisation row (`SELECT … FOR UPDATE`).

- [ ] **Step 1: Failing tests**:
  - `test_signup_creates_personal_org`: after `/api/auth/signup`, `membership` gives role admin and Everyone exists.
  - `test_invite_and_accept_moves_person_with_their_things`: B owns a project. A invites B's email, and B accepts. B's membership is in A's org with the invited role, B's old org is gone, and `Project.owner_id` is still B.
  - `test_accept_refused_while_others_in_my_org`: gives 409 with the exact copy.
  - `test_accept_wrong_email_is_not_found`: gives 404.
  - `test_expired_invite`: `expires_at` in the past gives 410 with the exact copy.
  - `test_member_cannot_invite`: gives 403 with the exact copy.
  - `test_invite_existing_member`: gives 409.
  - `test_last_admin_cannot_leave_or_be_demoted`: gives 409.
  - `test_concurrent_demotion_keeps_one_admin`: two admins each demote the other via `asyncio.gather` on separate sessions. Exactly one succeeds, and one admin remains.
  - `test_removed_member_gets_personal_org`: the removed user is an admin of a new org and still owns their project.
- [ ] **Step 2:** Run `uv run pytest tests/test_orgs_service.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `service.py` and the signup hook.
- [ ] **Step 4:** Run `uv run pytest tests/test_orgs_service.py tests/test_auth.py -v`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(orgs): invites, joining with your things, roles and the last-admin rule`.

### Task 3: Departments

**Files:**
- Modify: `services/zerolag/zerolag/orgs/service.py`
- Test: `services/zerolag/tests/test_orgs_departments.py`

**Interfaces:**
- Produces:
  - `async def create_department(db, by: User, name: str) -> Department`: admin only. The name is stripped and 1–60 characters.
  - `async def rename_department(db, by, department_id, name) -> Department`.
  - `async def delete_department(db, by, department_id) -> None`.
  - `async def set_department_members(db, by, department_id, user_ids: list[str]) -> list[str]`: every id must be a member of the org, or 422 `Everyone here must be in your organisation.`
  - `async def departments_of(db, user_id) -> list[Department]`: Everyone plus their departments. Later plans use it for sharing.
  - Removing a member, or a member leaving, deletes their `DepartmentMember` rows.

- [ ] **Step 1: Failing tests**:
  - `test_create_rename_delete`.
  - `test_duplicate_name_409`.
  - `test_everyone_cannot_be_renamed_or_removed`: gives 409 with the exact copy.
  - `test_members_must_be_in_org`: gives 422.
  - `test_departments_of_includes_everyone`.
  - `test_leaving_drops_department_rows`.
  - `test_member_cannot_manage_departments`: gives 403.
- [ ] **Step 2:** Run `uv run pytest tests/test_orgs_departments.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(orgs): departments, with Everyone always there`.

### Task 4: Organisation routes

**Files:**
- Create: `services/zerolag/zerolag/orgs/routes.py`; register in `services/zerolag/zerolag/app.py`
- Modify: `services/zerolag/zerolag/accounts/routes.py` (`_me` adds `organisation: {id, name, role}` and `pending_invites: [{id, organisation_name, invited_by_email, role, expires_at}]`)
- Modify: `services/zerolag/tests/test_route_sweep.py` (isolation cases for the new parametrised routes)
- Test: `services/zerolag/tests/test_orgs_routes.py`

**Interfaces:**
- Produces routes, all requiring login. Body routes use `require_json`.
  - `GET /api/organisation` → `{id, name, role, members: [{user_id, email, role, departments: [ids]}], departments: [{id, name, is_default, member_ids}], invites: [...]}`. The `invites` list is admin only, and empty for members.
  - `PATCH /api/organisation` `{name}` (admin; 1–80 characters).
  - `POST /api/organisation/invites` `{email, role}` → 201. `DELETE /api/organisation/invites/{id}`.
  - `POST /api/organisation/invites/{id}/accept`, `POST /api/organisation/invites/{id}/decline`.
  - `PATCH /api/organisation/members/{user_id}` `{role}`, `DELETE /api/organisation/members/{user_id}`, `POST /api/organisation/leave`.
  - `POST /api/organisation/departments` `{name}`, `PATCH /api/organisation/departments/{id}` `{name}`, `DELETE /api/organisation/departments/{id}`, `PUT /api/organisation/departments/{id}/members` `{user_ids}`.
- A member's `GET` shows colleagues' emails and roles. That's membership information, not private work.

- [ ] **Step 1: Failing tests**:
  - `test_get_organisation_shapes` (admin and member views).
  - `test_me_includes_organisation_and_pending_invites`.
  - `test_invite_accept_round_trip_over_http`.
  - `test_errors_are_the_exact_sentences`: one per row of the copy table.
  - `test_org_writes_committed_before_response`: follows the pattern in `test_commit_before_response.py`.
  - Isolation cases in `test_route_sweep.py`: a stranger gets 404 for another org's invite, member and department ids.
- [ ] **Step 2:** Run `uv run pytest tests/test_orgs_routes.py tests/test_route_sweep.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the routes, mapping `OrgError` to `HTTPException(status, detail)`.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(orgs): organisation API`.

### Task 5: The access module and the colleague sweep

**Files:**
- Create: `services/zerolag/zerolag/orgs/access.py`
- Modify: `services/zerolag/zerolag/sharing/access.py` (`agent_access` decides through `can`)
- Modify: `services/zerolag/tests/test_route_sweep.py` (add the colleague sweep)
- Test: `services/zerolag/tests/test_orgs_access.py`

**Interfaces:**
- Produces, in `zerolag/orgs/access.py`:
  - `Action = Literal["use", "edit", "manage"]`. `manage` covers delete, sharing and owner-only settings.
  - `async def can(db, user: User, action: Action, kind: str, owner_id: str, thing_id: str) -> bool`. In plan 1 it's true when `owner_id == user.id`. For `kind == "agent"` it's also true for `use` and `edit` when there's a `ProjectCollaborator` row. Existing collaborators keep working, including across organisations, until plan 2 turns them into co-editors. Plan 2 adds shares here; this is the only place access is decided.
  - `agent_access` keeps its signature and behaviour (`role` owner or collaborator, collaborator scope is the owner's) and calls `can`.
- The colleague sweep is `test_route_sweep_isolation_same_org`. It runs every `ISOLATION_CASES` entry with B invited into and accepted into A's organisation (role member) and expects 404, as `test_route_sweep_isolation` does for strangers. It runs `/api/organisation…` routes too, except those where a colleague legitimately gets 200: a `SAME_ORG_ALLOWED` set lists them, each with a one-line reason.
- Add one `/v1` case: B's personal token with reach "all" can't read A's agent (404).

- [ ] **Step 1: Failing tests**:
  - `test_can_owner`, `test_can_collaborator_use_and_edit_not_manage`, `test_can_stranger_false`, `test_can_colleague_false`.
  - The colleague sweep and the `/v1` case.
  - The sweep fails before `can` exists only if the module is missing, and must pass once it is. Record in the report that it passed. It's a guard for plan 2, not proof of new behaviour.
- [ ] **Step 2:** Run `uv run pytest tests/test_orgs_access.py tests/test_route_sweep.py -v`. Expected: FAIL (no `zerolag.orgs.access`).
- [ ] **Step 3:** Implement `can` and switch `agent_access` to it.
- [ ] **Step 4:** Run `uv run pytest tests/test_orgs_access.py tests/test_route_sweep.py tests/test_sharing_routes_open.py -v` plus the collaborator tests (`grep -l collaborator tests/*.py`). Expected: PASS.
- [ ] **Step 5:** Commit with `feat(orgs): one access check, and a sweep that a colleague without a share reaches nothing`.

### Task 6: Studio Organisation page

**Files:**
- Create: `apps/studio/lib/organisation.ts` (types and fetchers for the Task 4 routes)
- Create: `apps/studio/app/(studio)/organisation/page.tsx`, `apps/studio/components/studio/organisation/*`
- Modify: `apps/studio/components/studio/sidebar.tsx` (item `/organisation`, label "Organisation", lucide `Building2`, placed after Connections)
- Modify: the Home page (`apps/studio/app/(studio)/home/` and `components/studio/home/`): a notice for each pending invite. Copy: `<invited_by_email> invited you to join <organisation_name>.`, with buttons **Join** and **Decline**. Under the buttons, the line `Your agents, AI employees and memory come with you and stay private.`
- Test: `apps/studio/components/studio/organisation/*.test.tsx`, `apps/studio/lib/organisation.test.ts`

**Interfaces:**
- Consumes: the Task 4 routes and the `me` fields.
- The page has three sections:
  - **Name**: editable by admins.
  - **People**: email, role (an admin can change it), and Remove; plus an "Invite by email" field with a role choice, and pending invites with Withdraw.
  - **Departments**: Everyone first, marked "Everyone in your organisation", then each department with its members, which admins can edit.
  - Every member sees **Leave organisation**, which confirms first: `You'll move to an organisation of your own. Your things come with you.`
- Members see the page read-only, without invites.
- Errors show the route's sentence.

- [ ] **Step 1: Failing tests**:
  - The page renders all three sections for an admin.
  - A member sees no invite field and no role controls.
  - Inviting calls `POST /api/organisation/invites`.
  - Remove and Leave confirm before calling.
  - Everyone has no rename or delete.
  - The Home notice shows the exact copy, and Join calls accept and refreshes `me`.
- [ ] **Step 2:** Run `cd apps/studio && PATH=/opt/homebrew/opt/node@24/bin:$PATH npx vitest run components/studio/organisation lib/organisation`. Expected: FAIL.
- [ ] **Step 3:** Implement, following the patterns of the Skills and Connections pages.
- [ ] **Step 4:** Run the same, then `scripts/check ui`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(studio): Organisation page and invite notice`.

### Task 7: Docs and full check

**Files:**
- Modify: `docs/agent-builder-capability-levels.md` (Level 10 status: plan 1 built; mark the resolved open questions with the spec's decisions)
- Modify: `docs/guide.md` (an Organisation section: invites, roles, departments, Everyone, moving in with your things)
- Modify: `CLAUDE.md` (Levels line: Level 10 design approved 2026-12-18, plan 1 built; repo map row `…/orgs/`)

- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** Run `scripts/check`. Expected: all green (service, knowledge, ontology, templates, Studio).
- [ ] **Step 3:** Commit with `docs: Level 10 plan 1, organisations`.

## Rulings made while writing this plan

- **Org invites don't bypass invite-only sign-up.** On a Zerolag with `ZEROLAG_SIGNUP_EMAILS` or an invite-only list, the invited person also needs the platform invite. Every user is the admin of their own organisation, so letting org invites open sign-up would let anyone let anyone in. Cost if wrong: on hosted Zerolag, the platform admin has to let company colleagues in. Plan 5 (budget, platform admin) can relax this per organisation.
- **Sign-up always creates a personal organisation first.** An invited new person then joins with Join, the same flow as an existing user. One path, not two.
- **What happens to a removed member's things:** they stay theirs, in their new personal organisation. "Stop running" and transfer to another member come in plan 5, with the budget.
- **Existing cross-organisation collaborators keep access** until plan 2 converts collaborators into co-editors.
