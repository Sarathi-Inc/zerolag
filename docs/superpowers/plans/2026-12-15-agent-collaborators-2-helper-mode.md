# Agent Collaborators, Plan 2: AI Employee Helper Mode and the Helper Allowance

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** AI employees can be shared: a collaborator tests an employee in their own conversation with no access to the owner's memories and with every connected-app action held for the owner's approval, and everything any collaborator causes on a shared agent counts toward a per-agent daily helper allowance ($5 by default).

**Architecture:** Follow the outside-access precedent: a thread flag (`AssistantThread.helper_user_id`) copied to the job (`AssistantJob.actor_user_id`) and onto the job's model token (`ModelToken.actor_user_id`). Memory is switched off by the thread flag (same three checks as `outside`); the app gateway forces an approval for any token that carries an actor; `spend_refusal` adds a helper-allowance check for tokens with an actor. Collaborator-caused builder turns and saved-test runs mint their tokens with the actor and the agent id, so they count too.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (vitest).

**Spec:** `docs/superpowers/specs/2026-12-15-agent-collaborators-design.md` ("Owner's decisions after the builder check"). Plan 1 is merged (`a210e29`): `zerolag/sharing/` (access, invites, routes), role-aware Studio.

## Global Constraints

- Owner's decisions (2026-12-15): helper mode for AI employees — the collaborator's test chats are their **own conversation** (owned by the owner's account, marked as a helper thread, visible to both); in a helper thread the employee **recalls none of the owner's memories and writes nothing to memory or the history index**; any tool call that would act on the owner's connected apps (**read or write**) is **held for the owner's approval**, the collaborator sees "Waiting for the owner to approve."; built-in tools that touch no owner account (e.g. web search) run.
- Helper allowance: **$5.00 per shared agent per day by default**, owner-editable in the Share dialog (**0–1000, blank = default**). It counts everything a collaborator causes on that agent and also counts toward the owner's own limits. When used up the collaborator gets exactly: "This agent's helper allowance for today is used up. It renews at {when}." (`{when}` as in plan 1's limit sentences, e.g. "00:00 UTC on 16 Dec (in 3 h 12 m)"). The owner is not affected. The Share dialog shows helpers' spend today.
- Owner-only on an AI employee (unchanged from the spec): approving actions, routines (create/edit/enable/run now), pause/resume, the owner's own chat thread, outside access, deploy-level actions. Approvals are answered only by the owner.
- Plan 1 rules still hold: collaborators act as the owner's scope; never see the owner's account spend, limit or contact; anything a collaborator changes asks before an automatic release; strangers get 404.
- *My calls* (recorded for the owner): one live helper thread per (employee, collaborator), "New conversation" archives it; browser tools are not offered in helper threads; `knowledge_write` in a helper thread is held for approval (like outside); previews of plain agents share one session per agent and are **not** counted toward the allowance (shown in the docs); improvements a collaborator starts run on the improver's own token and are **not** counted either (they always ask the owner before release, per plan 1).
- Errors are plain sentences; writes commit before the response; Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tests on a branch-only database: `ZEROLAG_TEST_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5433/zerolag_test_helper…`.

## Review Focus

- **A helper asks the employee "what do you remember about me / the owner?"**: no owner memory in the prompt and memory tools answer that memory is off. Test in Task 3.
- **A helper asks the employee to read the owner's inbox**: the read is held for approval, not run. Test in Task 4.
- **The owner answers "Always allow" on a helper-triggered card**: the standing permission applies to the owner's runs; the next helper call still asks. Test in Task 4.
- **Allowance at 0**: every collaborator-caused model or tool call is refused with the helper sentence; the owner's own calls still work. Test in Task 2.
- **A collaborator removed mid-conversation**: their helper thread's next message is 404, and a waiting job stays visible to the owner. Test in Task 3.

---

### Task 1: Data

**Files:** Create `services/zerolag/migrations/versions/0043_helper_mode.py` (`down_revision = "0042"`); modify `assistant/models.py`, `proxy/tokens.py`, `connections/models.py`, `sharing/models.py`, `config.py`.
**Test:** `services/zerolag/tests/test_helper_data.py`

**Interfaces — Produces:**
- `AssistantThread.helper_user_id: str | None` (FK users CASCADE). The employee-chat unique index `uq_assistant_threads_employee_chat` predicate adds `helper_user_id IS NULL`; new partial unique index `uq_assistant_threads_helper_chat` on (`agent_id`, `helper_user_id`) where `helper_user_id IS NOT NULL AND archived_at IS NULL`.
- `AssistantJob.actor_user_id: str | None` (FK users SET NULL). `ModelToken.actor_user_id: str | None` (FK users SET NULL, indexed with `agent_id`). `Approval.requested_by: str | None` (FK users SET NULL).
- `ProjectShareSettings` (`project_share_settings`): `project_id` PK FK projects CASCADE, `helper_allowance_usd` Numeric(12,6) nullable.
- `Settings.helper_allowance_usd: Decimal = Decimal("5.00")`.
- `issue_token(..., actor_user_id: str | None = None)`.

- [ ] Step 1: tests — the two unique indexes (second live owner chat thread fails; one live helper thread per collaborator; owner chat + helper thread coexist); `issue_token(actor_user_id=…)` stores it; settings default `Decimal("5.00")`.
- [ ] Step 2: run — FAIL. Step 3: implement + migration (upgrade/downgrade verified on a scratch DB; `alembic heads` = one). Step 4: run — PASS; ruff.
- [ ] Step 5: commit `feat(sharing): helper threads, actors on jobs and tokens, and the helper allowance setting`.

---

### Task 2: Helper allowance

**Files:** `proxy/limits.py`, `builder/client.py` + `builder/loop.py` (collaborator turns), `versions/routes.py` + `versions/runs.py` + `employees/replay.py` (collaborator-started saved-test runs), `sharing/routes.py` + `sharing/service.py`.
**Test:** `services/zerolag/tests/test_helper_allowance.py`

**Interfaces:**
- Consumes: Task 1 columns.
- Produces:
  - `async def helper_allowance(db, project_id: str, settings) -> Decimal` (row value or the setting).
  - `async def helper_spent_today(db, agent_id: str, now: datetime) -> Decimal` — `UsageEvent` + `ToolEvent` joined to `ModelToken` where `ModelToken.agent_id == agent_id`, `ModelToken.actor_user_id IS NOT NULL`, since 00:00 UTC.
  - `spend_refusal` adds, after the owner checks: if `token.actor_user_id` and `token.agent_id`, and `helper_spent_today >= helper_allowance` → `Refusal(code="helper_limit", sentence="This agent's helper allowance for today is used up. It renews at {when}.", resets_at=next midnight)`. Add the prefix to `LIMIT_PREFIXES` so `is_limit_refusal` sees it; `for_collaborator` leaves it unchanged (it's the helper's own limit).
  - Collaborator builder turns mint their builder token with `agent_id=project.id` and `actor_user_id=<collaborator id>`; collaborator-started saved-test runs pass the actor through to the replay token.
  - `GET /api/projects/{id}/sharing` adds `"helperAllowanceUsd": "5.00"`, `"helperAllowanceIsDefault": bool`, `"helpersSpentTodayUsd": "0.42"`. New `PUT /api/projects/{id}/sharing/allowance` (`OwnerAgent`) body `{"helperAllowanceUsd": "7.50" | null}` → the sharing payload; outside 0–1000 or more than 2 decimals → 400 "The helper allowance must be between $0 and $1,000."

- [ ] Step 1: tests — collaborator turn's usage row has the actor and agent; owner turn's has none; allowance 0 → collaborator's next model call refused with the exact sentence, owner's call fine; spend under allowance passes; owner sets/clears allowance; validation sentence; `helpersSpentTodayUsd` sums only actor-tagged spend on that agent.
- [ ] Step 2–4: RED, implement, GREEN (+ `tests/test_limits.py`, `tests/test_sharing_*.py`, builder and case-run tests); ruff.
- [ ] Step 5: commit `feat(sharing): a daily helper allowance per shared agent`.

---

### Task 3: Helper conversations with no owner memory

**Files:** `sharing/access.py` (allow collaborators on employee projects), `sharing/service.py` + `sharing/routes.py` (invites allow employees; drop the "employee" refusal), `employees/routes.py` (collaborator-readable summary; helper-thread routes), `assistant/routes.py` (`_thread` lets the helper or the owner reach a helper thread), `assistant/runtime.py` (`start_job` copies `helper_user_id` → `actor_user_id`; `_identity` passes it to `issue_token`), `memory/tools.py` `_state`, `memory/history.py` (`index_batch`, `search`), `employees/spec.py` (no browser tools for helper jobs), `employees/tools.py` (`knowledge_write` held for helper jobs like outside), `employees/prompt.py` (helper chat section).
**Test:** `services/zerolag/tests/test_helper_threads.py`

**Interfaces — Produces:**
- `GET /api/employees/{project_id}/helper-thread` (collaborator via `Agent`) → the collaborator's live helper thread (creates it) `{threadId, messages…}` in the same shape as the owner's `GET /{id}/thread`. `POST /api/employees/{project_id}/helper-thread/new` archives it and starts a new one.
- `GET /api/employees/{project_id}` for a collaborator returns the summary with `chat_thread_id: null` (owner's thread hidden). `GET /api/employees` (list) stays the user's own.
- `GET /api/employees/{project_id}/helper-threads` (`OwnerAgent`) → `[{"threadId", "helperEmail", "updatedAt", "archived"}]`; the owner can read any of them through the existing thread routes (read-only for the owner: sending returns 409 "This is a collaborator's test conversation.").
- Owner-only employee routes stay owner-only (`_employee` by owner id): thread, thread/new, pause, resume, routines, outside.
- Helper prompt section (exact): "# This chat\nA collaborator is testing you on the owner's behalf. You don't know anything the owner told you before, and actions in the owner's apps wait for the owner to approve."

- [ ] Step 1: tests — collaborator opens helper thread (created once; second GET same id; owner's thread untouched); owner cannot post in it; a stranger 404s; memory: owner memory saved → helper job prompt has no about block and memory tools return memory-off; history search/index skip helper threads; no browser tools in the helper spec; `knowledge_write` returns `approval_required`; removed collaborator → 404 on their thread, owner still sees it; invite for an employee now works (state "ok").
- [ ] Step 2–4: RED, implement, GREEN (+ `tests/test_outside_trust.py tests/test_memory_history.py tests/test_employees*.py tests/test_assistant_*.py tests/test_sharing_*.py`); ruff.
- [ ] Step 5: commit `feat(sharing): collaborators test AI employees in their own memory-free conversation`.

---

### Task 4: App actions always wait for the owner

**Files:** `connections/tools.py` (`app_run` :~690, `app_propose` :~757), `connections/approvals.py` (`create` takes `requested_by`), `connections/approval_routes.py` (list/get include `requestedByEmail`), `assistant/tools.py` `around_tool` message for helper jobs.
**Test:** `services/zerolag/tests/test_helper_approvals.py`

**Interfaces — Produces:** when the calling token has `actor_user_id`, `app_run`/`app_propose` skip the read shortcut and the standing-permission shortcut and always create an approval with `requested_by=token.actor_user_id`; the helper's chat shows "Waiting for the owner to approve."; approvals responses add `"requestedByEmail": str | null`.

- [ ] Step 1: tests — helper read action → approval created, nothing executed, `requested_by` set; helper write with an existing standing permission → still an approval; owner's own run of the same read executes at once (control); owner approves → the helper job continues; owner "Always allow" on a helper card grants the standing permission but the next helper call still asks; collaborator calling `/api/approvals/*` gets nothing of the owner's (404/empty).
- [ ] Step 2–4: RED, implement, GREEN (+ `tests/test_approvals_*.py tests/test_connections_tools.py`); ruff.
- [ ] Step 5: commit `feat(sharing): a collaborator's app actions always wait for the owner`.

---

### Task 5: Plan-1 carry-overs

**Files:** `builder/loop.py` (scrub), `versions/routes.py` + `improve/routes.py` (per-case results), `feedback/routes.py` (status notes), Studio builder conversation page (`apps/studio/app/(studio)/agents/new/[id]/…`).
**Test:** extend `tests/test_sharing_project_views.py`; `apps/studio/tests/sharing.test.tsx`

- On a collaborator's builder turn, the copy of the transcript sent to the model also replaces, in earlier assistant **text** blocks, every company knowledge-base name and connected-app name the owner has that the latest plan doesn't use, with "[not shared]" (names taken from the owner's knowledge and connections at turn time). Stored transcript unchanged.
- For collaborators, per-case results (saved-test runs, improvement comparisons) and feedback `statusNote` go through `json_for_collaborator` (owner's limit text hidden).
- The builder conversation page shows "Shared by <ownerEmail>" and Leave for collaborators (reuse `SharingActions`).

- [ ] Steps: RED tests (a KB name in an earlier owner reply is absent from the collaborator turn's request; a per-case result with the owner's limit sentence reads `OWNER_LIMIT_MESSAGE` for the collaborator; Leave renders on the conversation page), implement, GREEN, commit `fix(sharing): close the plan-1 leftovers`.

---

### Task 6: Studio

**Files:** `apps/studio/components/studio/employee/employee-header.tsx` (Share for owners / `SharingActions` for collaborators), `apps/studio/app/(studio)/agents/[id]/layout.tsx` (load the employee summary for collaborators via `GET /api/employees/{id}`), `components/studio/employee/employee-chat.tsx` (collaborator uses the helper thread routes; "New conversation" → helper/new), a "Collaborators' test conversations" list for the owner on the employee page (from `/helper-threads`, read-only view), `components/studio/share-dialog.tsx` (allowance field with blank = default and placeholder "$5.00", helpers' spend today, copy for employees: "Collaborators test this AI employee in their own conversation. It doesn't remember you there, and anything in your apps waits for your approval. Their costs stay on your account, up to the daily helper allowance."), approvals UI shows "Asked while <email> was testing" when `requestedByEmail`, hide owner-only employee controls (Role tab pause/resume, routines editing, outside access) for collaborators, `lib/data/sharing.ts` + types.
**Test:** `apps/studio/tests/helper-mode.test.tsx`

- [ ] Steps: RED tests (share button on employee header for owner; collaborator sees helper chat and no Role controls; allowance field validation 0–1000/2 decimals, blank → null; approvals label; owner's helper-thread list), implement, `scripts/check ui` GREEN, commit `feat(studio): share AI employees in helper mode`.

---

### Task 7: Docs and full check

- [ ] README "Sharing an agent": AI employees can be shared in helper mode (own conversation, no memory of you, app actions wait for you), the helper allowance (default $5/day, set in the Share dialog), previews not counted. Remove "AI employees can't be shared yet".
- [ ] Full checks on a branch-only DB (as plan 1's final run). Commit `docs: sharing AI employees in helper mode`.
