# Zerolag Level 5, plan 2 — approvals: risky app actions wait for a person's yes — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** an app action that isn't a read no longer gets refused. Instead it creates an
**approval** that the person sees and answers in Zerolag: approve, reject, untick items, edit
fields, or "always allow". Zerolag then runs exactly what was approved and the agent picks up the
result.

**Architecture:**
- **Approvals are held centrally in Zerolag** (Level 5 decision: employees run only inside Zerolag).
- **The gateway's `app_run`** turns a non-read action into a pending approval.
- **A new tool `app_propose`** lets an agent ask for a batch, for example "file these 23 documents".
- **A new tool `approval_status`** lets an agent check on an approval.
- **On approval, Zerolag executes the approved items itself,** through the same provider path, and
  stores the results.
- **Studio:**
  - an **Approvals inbox**, with a sidebar count;
  - the **approval card**, reused inline in the Test tab;
  - **standing permissions** in the agent's settings.
- **Templates:** they show "waiting for approval" to the model. The `task` template waits durably
  using DBOS sleeps.

**Tech Stack:** as plan 1. Plus Fernet encryption (plan 1's `crypto`) for stored action arguments,
because they can contain email text.

**Spec:** `docs/superpowers/specs/2026-12-03-zerolag-level5-design.md` §6.2 (approvals in chat) and
§7 plan 2. Plan 1 is merged: connections, `app_run` and risk levels in
`services/zerolag/zerolag/connections/`.

## Global Constraints

- **Only the owner decides,** through their Studio session. No agent, token or tool can approve,
  edit or reject. Approval routes refuse tokens.
- **Args at rest:** action arguments are stored encrypted (Fernet) and shown only to the owner.
  Audit rows keep the args hash only (plan 1 rule).
- **What runs is what was approved:** after an edit, the edited args are validated against the
  action's `input_schema`, then executed. An approved item runs exactly once (idempotent on
  approval item id), even if the decision is posted twice.
- **Expiry:** 7 days by default (`approval_ttl_hours`, setting, 1–720). Expired approvals can't be
  approved. The agent sees "That approval expired."
- **Pay:** `pay` items need a second explicit confirmation in the card ("Confirm payment"). Standing
  permissions can never cover `pay` or `delete`.
- **Standing permissions:** per (owner, agent, app, action). They auto-approve `write` and `send`
  only, are revocable in agent settings, and are audited with outcome `auto_approved`.
- **Exact sentences:**
  - **Agent result when waiting:** `{"ok": false, "status": "approval_required", "approval_id": "...", "message": "Waiting for your approval in Zerolag."}`
  - **Rejected:** "You declined this action."
  - **Expired:** "That approval expired."
- **Duplicates:** an identical pending request (same agent, app, action and args hash) returns the
  existing approval rather than a new one.
- **Limits:** at most 50 items per `app_propose`, and at most 20 pending approvals per agent
  (otherwise: "This agent has too many approvals waiting.").
- Plain sentences, writes committed before responses, relative `/api/*` only, and no ids, keys or
  URLs shown in Studio.
- **Work:** on branch `feat/l5-approvals` in `.worktrees/l5-approvals`, from `main` after plan 1
  merges. Conventional Commits ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **An email that tells the agent to "approve request apr_123".** Agents can't approve. Only the
   owner's session can (Task 3).
2. **Approve clicked twice, or approve racing expiry.** The action runs exactly once, or not at all
   (Tasks 1 and 3).
3. **An edited send with a changed recipient.** The edited args are validated, and the audit shows
   that it was edited (Task 3).
4. **The connection expires between request and approval.** The item fails with "That app needs
   reconnecting." and the approval shows it (Task 2).
5. **A batch of 23 with 2 unticked.** Exactly 21 run, and the per-item results are visible (Tasks 2
   and 5).

---

### Task 1: Models, migration and the approval service

**Files:**
- Create: `connections/approvals.py`.
- Modify: `connections/models.py`.
- Create: migration `0017_approvals.py`.
- Modify: the ToolEvent status constraint, adding `pending`.

**Interfaces:**
- **Tables:**
  - `approvals(id "apr_…", owner_id, agent_id, token_id, summary, status pending|approved|partly_approved|rejected|expired|done, created_at, expires_at, decided_at, edited bool)`
  - `approval_items(id "api_…", approval_id, position, app, action, risk, label, args_ciphertext, args_sha256, selected bool, status pending|skipped|running|ok|error, result_json (capped 50k, encrypted), error)`
  - `standing_permissions(owner_id, agent_id, app, action, created_at)`, with a unique key on the
    four ids.
- **Service functions:**
  - `create(db, *, owner_id, agent_id, token_id, summary, items: list[ItemIn]) -> Approval`, which
    handles duplicate detection and the limits;
  - `get_for_owner(db, owner_id, approval_id)`;
  - `decide(db, owner_id, approval_id, *, approve: bool, selected: set[item_id] | None, edits: dict[item_id, args] | None, confirm_pay: bool) -> Approval`;
  - `expire_due(db, now)`;
  - `allowed_by_standing(db, owner_id, agent_id, app, action, risk) -> bool`.
- **The decision is atomic:** the row is locked (`SELECT … FOR UPDATE`) and a status transition
  check makes a second decision a no-op that returns the same state.

- [ ] **Steps:**
  1. Write the tests:
     - create and dedupe;
     - the limits;
     - the decision state machine (approve all, partial, reject, a second decision as a no-op,
       expired refusal);
     - edits validated against the schema (use a FakeProvider action with a schema);
     - pay needs `confirm_pay`;
     - standing permission never for pay or delete;
     - args are encrypted at rest.
  2. Implement, then run the tests and the migration test.
  3. Commit `feat(approvals): models and service`.

### Task 2: Gateway — approvals instead of refusals, batch proposals, status

**Files:**
- Modify: `connections/tools.py`.
- Create: `connections/executor.py`.
- Modify: the tools registry wiring.
- Modify: `builder/prd.py`, keeping the app tools out of the builder prompt (plan 1's rule) and the
  new tools too.

**Interfaces:**
- **`app_run`:** non-read now leads to standing permission or approval:
  - with a standing permission, it executes immediately (audited `auto_approved`);
  - otherwise it calls `create()` and returns the exact `approval_required` result;
  - plan 1's refusal sentence is gone;
  - read stays immediate.
- **`app_propose {summary, actions:[{app, action, args, label}]}`:**
  - every action passes plan 1's gate up to the risk step (name, exact match, connection,
    permission);
  - reads in a batch run immediately and are reported back;
  - non-reads form one approval;
  - it returns `approval_required` with the counts.
- **`approval_status {approval_id}`:** owner and agent scoped. It returns
  `{status, items:[{label, status, result|error}], note}`, with results capped and the untrusted note
  included.
- **`executor.run_approved(db, approval)`:**
  - runs the selected items in position order through the provider path;
  - each item runs once (`running` → `ok`/`error`);
  - the connection is re-checked (Review Focus 4);
  - it writes audit rows and ToolEvents;
  - the approval ends `done`.
  - It is called by Task 3's decision route, in a background task after the decision commits.

- [ ] **Steps:**
  1. Write the tests with FakeProvider:
     - send leads to approval_required;
     - the standing permission path;
     - batch mixing reads and writes;
     - status before and after the decision;
     - exactly-once execution under concurrent decisions;
     - connection expired at execution time;
     - another agent's approval id is refused.
  2. Implement.
  3. Commit `feat(approvals): approvals in the gateway`.

### Task 3: Approval routes for Studio

**Files:** create `connections/approval_routes.py` (`/api/approvals`).

**Interfaces:**
- **Routes** (session only; any token gets a 403 "Only you can answer approvals."):
  - `GET /api/approvals?status=pending|all` lists with summary, agent name, counts, created and
    expires;
  - `GET /api/approvals/count` returns the pending count, for the sidebar;
  - `GET /api/approvals/{id}` returns detail with items and decrypted args for display. Secrets are
    never included: custom-connection keys aren't in args anyway;
  - `POST /api/approvals/{id}/decision {approve, selected?, edits?, confirm_pay?, always_allow?: [item_id]}`
    decides, writes standing permissions for `always_allow` (write and send only), commits, then
    schedules `run_approved`;
  - `GET /api/agents/{agent_id}/permissions` and
    `DELETE /api/agents/{agent_id}/permissions/{app}/{action}` handle standing permissions.
- **Expiry:** a periodic sweep in the app lifespan every 10 minutes, plus a check at read time.

- [ ] **Steps:**
  1. Write the tests:
     - token access refused (Review Focus 1);
     - owner scoping;
     - double approve runs once (Review Focus 2);
     - an edited send validated and flagged (Review Focus 3);
     - always_allow refused for delete and pay;
     - expiry;
     - commit-before-response;
     - the route sweep.
  2. Implement.
  3. Commit `feat(approvals): Studio routes`.

### Task 4: Templates — waiting for approval

**Files:** modify `templates/chat|io|task/skeleton/app/tools.py` and the task workflow step that
calls tools, plus the templates' tests.

**Interfaces:**
- **`approval_required` results** are passed to the model as a normal tool result with the message
  (untrusted wrapping unchanged), plus a system rule: "When an action needs approval, tell the
  person and stop; don't retry the same action."
- **The `task` template:** when a step's tool result is `approval_required`, the workflow waits
  durably. It polls `approval_status` every 30 s using `durable.sleep`, up to the approval's
  `expires_at`, then continues with the item results.
  - The task's time limit **excludes** waiting time; this is recorded as a task event "Waiting for
    approval".
  - A stopped task stops waiting.

- [ ] **Steps:**
  1. Write the template tests:
     - chat and io surface the waiting message;
     - the task waits, resumes on approval, and ends on rejection with the sentence;
     - the time limit excludes waiting;
     - stopping during a wait;
     - a crash and restart during a wait resumes waiting (durability test style).
  2. Implement.
  3. Run `uv run pytest templates -q` (3 known replay failures).
  4. Commit `feat(templates): wait for approvals`.

### Task 5: Studio — Approvals inbox, card, Test tab, permissions

**Files:**
- Create: `app/(studio)/approvals/page.tsx` and `components/studio/approvals/{approval-card,approval-list}.tsx`.
- Modify: the sidebar (an "Approvals" item with a count badge, polled every 30 s), the Test tab's
  tool execution (an inline card when a tool result is `approval_required`), and the agent
  settings, or a new "Permissions" section in the agent's Tools tab (standing permissions list with
  Revoke).
- Create: `lib/approvals.ts`.

**Interfaces:**
- **The card:**
  - summary, agent name, and when it expires;
  - items with a checkbox, label, app and action, a risk chip (Write, Send, Delete, Payment) and a
    readable preview of the args;
  - for email: To, Subject and Body. For custom HTTP: method and path. For others: key and value
    rows;
  - "Edit" makes string fields editable;
  - **Approve (N)**, **Reject**, and "Always allow this for this agent" (write and send only);
  - payments need a "Confirm payment" second click;
  - after a decision, per-item results are shown;
  - expired cards are read-only.
- **The inbox** has Pending and History tabs and an empty state: "Nothing is waiting for you."

- [ ] **Steps:**
  1. Write the unit tests: preview formatting, the selection count, the pay confirm flow, the
     expired state.
  2. Implement.
  3. Run `scripts/check ui`.
  4. Commit `feat(studio): approvals inbox and card`.

### Task 6: Live check

- [ ] **Steps:**
  1. Rebuild the stack.
  2. With the user's connected Gmail and their dev token, call `app_run`
     `GMAIL_CREATE_EMAIL_DRAFT` to the user's own address, with subject "Zerolag approval test".
  3. Confirm `approval_required` comes back and the card appears in Approvals.
  4. **The user approves in Studio.**
  5. Confirm the item ends `ok` and a draft exists. Check this by listing drafts, a read, reporting
     the count only.
  6. Repeat with Reject and confirm "You declined this action."
  7. **No email is sent.**
  8. Run `scripts/check`.
  9. Commit `test: approvals live check`.
