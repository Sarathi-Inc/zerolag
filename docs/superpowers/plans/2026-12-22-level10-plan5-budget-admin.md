# Level 10 plan 5 — Organisation budget, the admin page, and handing over a leaver's things: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- An organisation can have a daily and a monthly total, set by the platform admin. Each person has a daily share that the organisation admin can change. Both are enforced, and refusals name which limit was hit.
- The Organisation page shows admins each person's share and today's spend.
- An organisation admin can hand a leaver's shared agents, AI employees and skills to another member.

**Architecture:**
- **A person's share is today's per-person daily cap** (`users.daily_cap_usd`, null = the default), so nothing changes for one-person accounts.
- **New nullable organisation totals** (`organisations.daily_cap_usd`, `monthly_cap_usd`). **Null means "no organisation limit"**: only the people's shares apply. So adding a member never shrinks anyone, and self-hosted installs keep working.
- **Organisation spend** is the sum of the current members' usage (`usage_events` + `tool_events` by `owner_id`, which is already the paying person since plans 2a–2c), counted in the organisation's day (`organisations.timezone`, null = UTC).
- **Handing over** (transfer) rewrites the owner of the agent (or team) and of everything that is part of it. It leaves behind the old owner's personal use data and their app connections, and rewrites the thing's shares.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (Node 24: `export PATH=/opt/homebrew/opt/node@24/bin:$PATH`), vitest (node-only).

**Spec:** `docs/superpowers/specs/2026-12-18-level10-organisations-design.md`, sections "Budget" and "Admin page (organisation)" (approved).

**Parallel work.** Plan 4 (memory and connection sharing) runs in another session on `feat/l10-plan4`. It uses migrations 0076–0079 on its branch and changes `connections/`, `memory/`, `home/routes.py` approvals, `orgs/shares.py` (kinds `memory`, `connection`, `approver_id`) and `orgs/access.py`.
- Keep this plan's changes to `orgs/shares.py` and `orgs/access.py` small and additive: new functions only, no edits to existing ones unless a task names them.
- Number migrations from main's head. Plan 4 merged first, so this plan's migrations are `0083` and `0084` (renumbered again after agents-inside plan 1 took `0082`).
- Merge `main` into this branch whenever it moves.

## Global Constraints

- Branch `feat/l10-plan5` from main `25e33441`. The first migration is `0083` (renumbered after plan 4 and agents-inside plan 1 merged).
- `orgs/access.py` remains the only place access is decided. Organisation-admin checks reuse `orgs.service._admin` / the existing admin dependency.
- **Limits order** in `limit_refusal`: disabled → person daily → person monthly → organisation daily → organisation monthly. `spend_refusal` keeps its later checks (agents' share, helper allowance, token cap) unchanged.
- **Who counts:** usage counts against `owner_id` on usage/tool events (the person who ran it). A deployed agent's public traffic counts against its owner, as today. A personal token's cap stays `min(token cap, person's share)`, as today.
- **Organisation totals:** null = no organisation limit. The platform admin (`users.is_admin`, `/api/admin`) sets them; an organisation admin can't. Amounts are dollars with 2 decimals, `>= 0`. Changing a total takes effect on the next request.
- **Person share:** `users.daily_cap_usd`. An organisation admin of the person's organisation can set it, or clear it back to the default. The platform admin keeps its existing per-user controls (founding-admin rule unchanged). The monthly per-person cap stays platform-only.
- **Migration (spec):** "an existing user's current daily and monthly caps become their one-person organisation's total and their own share". For a one-person organisation, copy the member's `daily_cap_usd` / `monthly_cap_usd` (null stays null) to the organisation. Organisations with more than one member get null totals. `organisations.timezone` is set to its first admin's `users.timezone`. `create_personal_org` sets `timezone` from the user.
- **Refusal sentences** (verbatim):
  - `Your organisation has used its daily budget. It renews at {when}. An admin of your organisation can ask Zerolag to raise it.` (code `org_daily_limit`)
  - `Your organisation has used its monthly budget. It renews at {when}. An admin of your organisation can ask Zerolag to raise it.` (code `org_monthly_limit`)
  - They never show the organisation's amount or spend. `with_contact` adds the platform contact for these codes as it does for `daily_limit`.
  - The existing person sentences (`You've reached your daily spending limit of …`) are unchanged.
- **Privacy on the admin page:** an organisation admin sees each member's email, role, departments, share and **today's spend total**. Never per-agent, per-thread or per-tool breakdowns, and never anything about private work.
- **Invites limit (parked item):** at most 20 invites created per organisation in a rolling 24 hours. The 21st gets `Your organisation has sent 20 invites today. Try again tomorrow.` (HTTP 429).
- **No working admin (parked item):** the platform admin's organisations list flags an organisation whose every admin is disabled (`users.disabled_at`), and can make one of its enabled members an admin.
- **Handing over (transfer):**
  - Who: an organisation admin.
  - From: a member being removed, or someone who has left the organisation and still owns things shared with it.
  - To: a current, enabled member of the same organisation who isn't the giver.
  - What can be handed over: agents and AI employees the giver owns **that have a share in this organisation** (any audience), and skills likewise. A lead AI employee moves together with its team members, if the giver owns them.
  - Copy: button `Hand over`; success `Handed over to <email>.`; refusals `<email> isn't a member of your organisation.`, `Nothing of theirs is shared with your organisation.`
  - Skill name clash in the receiver's library: the moved skill is renamed `<name> (from <giver email>)`.
- Errors are plain sentences; writes are committed before the response; never leak keys, URLs or headers.
- Commits: Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Organisation total hit by one person's heavy use** (an AI employee routine). Everyone in the organisation is refused with the organisation sentence, not their personal one. A person who is under their own share still sees the organisation sentence. (Task 1: `test_org_total_refuses_every_member`.)
2. **Someone left the organisation mid-day.** Their spend today stops counting toward the old organisation's total and doesn't count toward the new one's. (Task 1: `test_org_spend_counts_current_members_only`.)
3. **A handed-over employee keeps working for colleagues.** After the handover, a colleague who used it through an organisation share still can, and the new owner pays. The old owner's threads, memory, approvals and app connections are never visible to the new owner. (Task 4: `test_handover_keeps_shares_and_leaves_private_data`.)
4. **A handed-over deployed agent's public traffic** bills the new owner. Its address and key keep working. (Task 4: `test_handover_deployed_agent_bills_new_owner`.)
5. **A colleague's agent pins the giver's shared skill.** After the skill moves, the pin still resolves to the same skill. (Task 4: `test_pins_follow_handed_over_skill`.)

---

### Task 1: Organisation totals and their enforcement

**Files:**
- Create: `services/zerolag/migrations/versions/0083_org_budget.py`
- Modify: `services/zerolag/zerolag/orgs/models.py` (`Organisation.daily_cap_usd`, `monthly_cap_usd` `Numeric(12, 6)` nullable, `timezone` String nullable)
- Modify: `services/zerolag/zerolag/orgs/service.py` (`create_personal_org` sets `timezone`)
- Modify: `services/zerolag/zerolag/proxy/limits.py`
- Modify: the Studio limit-code type and any switch over limit codes (grep `agent_share_limit` under `apps/studio/`)
- Test: `services/zerolag/tests/test_org_budget.py`, `services/zerolag/tests/test_migrations.py` (head pin)

**Interfaces:**
- Produces:
  - `LimitCode` gains `"org_daily_limit"` and `"org_monthly_limit"`. `limit_code()` recognises both sentences.
  - `async def org_spent_between(db, org_id: str, start: datetime, end: datetime) -> Decimal`: current members' usage plus tool spend.
  - `async def org_spent_today(db, org_id: str, now: datetime) -> Decimal` and `org_spent_this_month(...)`: in the organisation's timezone.
  - `limit_refusal(db, user, settings, now)`: same signature, now also checks the person's organisation after their own limits.

- [ ] **Step 1: Write the failing tests** in `test_org_budget.py`:

```python
async def test_no_org_total_means_only_shares(db): ...           # null totals: only the person's cap refuses
async def test_org_total_refuses_every_member(db): ...           # A spends $5 of a $5 org total; B (spent $0, share $20) gets org_daily_limit sentence verbatim
async def test_person_share_checked_before_org(db): ...          # both exceeded -> person daily sentence
async def test_org_monthly_total(db): ...
async def test_org_spend_counts_current_members_only(db): ...    # leaver's spend drops out of the old org; not added to the new one
async def test_org_day_uses_org_timezone(db): ...                # org tz Asia/Kolkata: spend at 23:00 UTC yesterday counts today
async def test_org_sentence_never_shows_amount(db): ...          # no "$" in the org sentences
async def test_token_cap_still_inside_share(db): ...             # unchanged behaviour
```
Migration tests in `test_migrations.py` (or a new `test_org_budget_migration.py`): a one-person org whose user had `daily_cap_usd=12`, `monthly_cap_usd=100` gets those totals. An org of two gets nulls. The timezone is copied from the first admin.

- [ ] **Step 2: Run them to make sure they fail.**
Run: `cd services/zerolag && uv run pytest tests/test_org_budget.py -q`
Expected: FAIL.

- [ ] **Step 3: Implement** the migration (revises `0077`), the model columns, the helpers and the two refusals in `limit_refusal`. The day/month bounds use `day_bounds(now, org.timezone)`, and the `{when}` text uses the person's own timezone (`_when(at, now, user.timezone)`). Update the Studio limit-code union so the new codes are recognised wherever codes are switched on, with no new UI.

- [ ] **Step 4: Run the tests.**
Run: `cd services/zerolag && uv run pytest tests/test_org_budget.py tests/test_limits*.py tests/test_migrations.py tests/test_proxy*.py -q`
Expected: PASS.

- [ ] **Step 5: Commit** `feat(limits): an organisation's daily and monthly totals`.

---

### Task 2: Platform admin: organisations, their totals, and organisations without a working admin

**Files:**
- Modify: `services/zerolag/zerolag/accounts/admin_routes.py`
- Create: `apps/studio/components/studio/admin/organisations-section.tsx`
- Modify: `apps/studio/app/(studio)/settings/admin/page.tsx`, `apps/studio/lib/data/admin.ts`
- Test: `services/zerolag/tests/test_admin_orgs.py`, a vitest for any pure helper

**Interfaces:**
- Consumes: Task 1 columns and `org_spent_today` / `org_spent_this_month`.
- Produces (`/api/admin`, platform admins only, as today's admin routes):
  - `GET /organisations` → `{organisations: [{id, name, members: int, admins: [email], no_working_admin: bool, daily_cap_usd: str|null, monthly_cap_usd: str|null, spent_today: str, spent_this_month: str}]}`, sorted by name.
  - `PATCH /organisations/{org_id}` body `{daily_cap_usd?: str|null, monthly_cap_usd?: str|null}`. Null clears the total. Same founding-admin rule as per-user caps (`is_founding_admin`).
  - `POST /organisations/{org_id}/admins` body `{user_id}`: makes an enabled member an admin. Allowed only when `no_working_admin` is true. Otherwise 409 `This organisation already has a working admin.`

- [ ] **Step 1: Write the failing tests:** listing with spends; setting and clearing totals; a non-founding admin is refused like the per-user caps; a non-admin gets the existing 403/404; `no_working_admin` is true when every admin is disabled; promoting works only then; the promoted user must be an enabled member of that organisation.
- [ ] **Step 2: Run them to make sure they fail.** `cd services/zerolag && uv run pytest tests/test_admin_orgs.py -q`
- [ ] **Step 3: Implement** the routes and the Studio section. A table with name, members, admins, today/month spend, and editable daily/monthly totals (blank = "No limit"). Use the same input and save pattern as `users-section.tsx`. A `No working admin` badge with a `Make admin` picker of enabled members.
- [ ] **Step 4: Run** the service tests above and `export PATH=/opt/homebrew/opt/node@24/bin:$PATH && cd apps/studio && npx vitest run components/studio/admin`.
- [ ] **Step 5: Commit** `feat(admin): organisations with their totals, and a fix for organisations without a working admin`.

---

### Task 3: The organisation admin page: shares, spend, budget, and the invites limit

**Files:**
- Modify: `services/zerolag/zerolag/orgs/routes.py`, `services/zerolag/zerolag/orgs/service.py` (`invite`)
- Modify: `apps/studio/components/studio/organisation/people-section.tsx`, `organisation-view.tsx`
- Create: `apps/studio/components/studio/organisation/budget-section.tsx`
- Test: `services/zerolag/tests/test_org_shares_budget.py`, `services/zerolag/tests/test_orgs_routes.py` (extend), Studio vitest for pure helpers

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `GET /api/organisation` for an admin adds `budget: {daily_cap_usd: str|null, monthly_cap_usd: str|null, spent_today: str, spent_this_month: str}`. Each member gains `share_usd: str` (effective daily cap), `share_is_default: bool` and `spent_today: str`. Non-admins get none of these fields.
  - `PUT /api/organisation/members/{user_id}/share` body `{daily_cap_usd: str|null}` (null = back to default). Admin only; the person must be in the admin's organisation. Returns the member row.
  - `service.invite` refuses the 21st invite in 24 hours with the Global Constraints sentence (429).

- [ ] **Step 1: Write the failing tests:**
  - An admin sees shares and spends; a member doesn't.
  - Setting a share changes `limit_refusal` for that person at once.
  - Clearing a share returns it to the default.
  - An admin can't set the share of someone in another organisation (404).
  - The response never contains per-agent, per-thread or per-tool spend (assert the member keys exactly).
  - 20 invites pass and the 21st is refused verbatim.
- [ ] **Step 2: Run them to make sure they fail.**
- [ ] **Step 3: Implement.** The budget section, shown to admins:
  - Today's and this month's spend against the totals, or `No organisation limit. Each person's share applies.` when a total is null.
  - The line `Zerolag sets your organisation's totals.`
  - The people list gains share (editable by admins: amount or `Default`) and today's spend.
- [ ] **Step 4: Run** the service tests and `scripts/check ui` (Node 24).
- [ ] **Step 5: Commit** `feat(orgs): each person's share and spend on the Organisation page`.

---

### Task 4: Handing over a leaver's shared things

**Files:**
- Create: `services/zerolag/zerolag/orgs/handover.py` (service)
- Modify: `services/zerolag/zerolag/orgs/routes.py` (routes)
- Modify: `services/zerolag/zerolag/skills/library.py` (pin resolution via previous owner)
- Create: migration `0084_skill_previous_owner.py` (`skills.previous_owner_id` String nullable, indexed)
- Test: `services/zerolag/tests/test_handover.py`

**Interfaces:**
- Produces:
  - `async def handover_candidates(db, admin: User, giver_id: str) -> dict`: `{agents: [{id, title, kind, team_members: [title]}], skills: [{id, name}]}`. It lists the things the giver owns that have a `Share` whose audience is the admin's organisation, one of its departments, or a member of it.
  - `async def hand_over(db, admin: User, giver_id: str, receiver_id: str, project_ids: list[str], skill_ids: list[str]) -> None`.
  - Routes: `GET /api/organisation/members/{user_id}/handover`, `POST /api/organisation/members/{user_id}/handover` body `{to_user_id, project_ids, skill_ids}`. Also `GET /api/organisation/former-members`: people who are no longer members but own things shared with this organisation, as `[{user_id, email, things: int}]`.

**What moves (rewrite `owner_id` → receiver), for each project moved (a lead brings its team members owned by the giver):**
- `projects`, `prd_versions`, `builder_turns`, `builds`, `agent_versions`, `agent_changes`, `saved_cases`, `case_runs`, `agent_runtimes`, `employees`, `team_builds`, `agent_autonomy`, `deploy_events`, `release_watch`, `notices` (rows with this `project_id`), `improvements`, `feedback_items`, `employee_can_ask` (between moved agents; links to agents not moved are deleted), `handoffs` rows between moved agents.
- The agent's own knowledge base (`knowledge.knowledge_bases` with `level='agent'` and this `agent_id`): `account_id` → receiver. Its graph rows stay under the old account (graph mode is off by default), so the documents keep working in text search. Record this as known in the docs.
- Model tokens of the agent's runtime (`agent_runtimes.agent_token_id` and employee tokens with this `agent_id` and an agent purpose): `owner_id` → receiver, so traffic bills the receiver. The agent key and address stay.
- `shares` of kind `agent`/`skill` for moved things: `owner_id` and `created_by` → receiver. A person share whose `audience_id` is the receiver is deleted (they own it now).
- Skills: `skills.owner_id` → receiver, `previous_owner_id` → giver. Rename on a clash (Global Constraints).

**What does not move (stays with, or is removed from, the giver):**
- The giver's threads, jobs, messages, memory, history, approvals, standing permissions, app calls, tool events, usage events, browser runs and preview sessions: untouched.
- Their app connections and browser profiles: untouched. The agent will use the receiver's connections; its app permissions (`agent_app_permissions`) stay as they are.
- Removed: the giver's `employee_routine_people` rows for moved employees (routines are off for the receiver until they turn them on), the giver's outside-access keys for moved employees (`employee_keys` revoked: outside addresses are owner-only), and moved project ids pruned from the giver's `personal_tokens.project_ids`. Running jobs on moved agents are stopped with the existing `stop_jobs_out_of_reach` for the giver.
- Deployed containers keep running. Their `zerolag.owner` label is updated by redeploying through the existing redeploy path in the background, billed to the receiver.

**Pins:** skill resolution by `{name, ownerId}` falls back to a skill with `previous_owner_id == ownerId` and the same original name when the owner no longer has it.

- [ ] **Step 1: Write the failing tests** in `test_handover.py`:

```python
async def test_candidates_only_things_shared_with_this_org(db): ...
async def test_only_an_admin_hands_over_to_a_current_member(db): ...       # member 403; receiver in another org -> "<email> isn't a member of your organisation."
async def test_handover_moves_agent_and_its_parts(db): ...                 # every listed table's rows for the project now carry the receiver
async def test_handover_keeps_shares_and_leaves_private_data(db): ...      # colleague still reaches it; giver's threads/memory/approvals/connections unchanged and not visible to receiver
async def test_handover_lead_brings_team(db): ...
async def test_handover_deployed_agent_bills_new_owner(db): ...            # runtime token owner == receiver; proxy spend counted for receiver
async def test_skill_clash_renamed(db): ...
async def test_pins_follow_handed_over_skill(db): ...
async def test_former_member_things_can_be_handed_over(db): ...           # giver already left; their org-shared employee is listed and handed over
async def test_giver_jobs_stopped_and_keys_revoked(db): ...
```

- [ ] **Step 2: Run them to make sure they fail.** `cd services/zerolag && uv run pytest tests/test_handover.py -q`
- [ ] **Step 3: Implement** in one transaction per handover, under the giver's and receiver's advisory locks (the pattern in `orgs/service.py` `_locked_membership`). Add a test-side check that the list of "moves" tables above matches every table with both `owner_id` and `project_id` columns, except the explicitly excluded ones. That way a future table can't be silently missed.
- [ ] **Step 4: Run** `tests/test_handover.py` plus the sharing, employee, skills and runtime tests (`tests/test_shar*.py tests/test_employee*.py tests/test_skills*.py tests/test_runtime*.py`).
- [ ] **Step 5: Commit** `feat(orgs): an admin hands a leaver's shared agents, AI employees and skills to a colleague`.

---

### Task 5: Handing over in the Studio, then docs and the full check

**Files:**
- Modify: `apps/studio/components/studio/organisation/people-section.tsx` (the remove flow offers `Hand over` first when the person has candidates), `organisation-view.tsx`
- Create: `apps/studio/components/studio/organisation/handover-dialog.tsx`, `former-members-section.tsx`
- Modify: `docs/agent-builder-capability-levels.md` (Level 10 status: plan 5 built), `CLAUDE.md` (Levels line), `docs/guide.md` (budget, admin page, handover), `README.md` only if it describes limits
- Test: vitest for the dialog's pure helpers

- [ ] **Step 1: Write the failing tests:** the helper that builds the dialog's list (agents with their team members, skills) and the receiver options (current enabled members except the giver).
- [ ] **Step 2: Implement** the dialog (checkbox list, receiver picker, `Hand over`, success toast `Handed over to <email>.`) and the former-members section (admins only: `Things left by former members`).
- [ ] **Step 3: Docs.** Record the decisions: null totals mean no organisation limit; the platform admin sets totals; organisation admins set shares; the 20-invites-a-day limit; handover rules, including that the agent's graph stays with the old account and that apps use the receiver's connections. Parked for later: letting a platform-approved organisation's invites open invite-only sign-up.
- [ ] **Step 4: Full check.** `export PATH=/opt/homebrew/opt/node@24/bin:$PATH && caffeinate -i scripts/check` from the worktree root. The builder prompt and tools are unchanged, so no evals.
- [ ] **Step 5: Commit** `feat(studio): hand over a leaver's things; docs: Level 10 plan 5`.
