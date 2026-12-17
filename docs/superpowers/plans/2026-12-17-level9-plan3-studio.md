# Level 9 plan 3 — Can ask, trace, "Asked by", send-back feedback — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Finish Level 9: the owner edits an AI employee's Can ask list in the Studio, sees every hand-off of a task in one trace with each member's cost, sees which runs were "Asked by" another agent, sees the chain on approval cards, and a sent-back answer becomes feedback for the member that gave it.

**Architecture:** Backend: a sent-back hand-off writes a `FeedbackItem` (new source `"handoff"`) on the member's run, which Level 8 treats like end-user feedback (always asks); a Can ask change tops up a lead's Core tests with a hand-off case; the employee runs API marks hand-off runs with who asked. Studio: a `lib/data/handoffs.ts` client over plan 1's routes; a "Can ask" block on the Role tab; a `HandoffTrace` component on Delegate tasks and employee runs; "Asked by" in Work; the chain line on approval cards. Docs: Level 9 is built.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async; Next.js Studio (read `apps/studio/AGENTS.md` and `node_modules/next/dist/docs/` before writing Studio code); vitest with `renderToStaticMarkup` (no testing-library); Node ≥ 20.19 (`/opt/homebrew/opt/node@24/bin`).

**Spec:** `docs/superpowers/specs/2026-12-17-zerolag-level9-multi-agent-design.md` (sections 4, 6, 7).

## Global Constraints

- Plan 1 routes (owner session only): `GET/PUT /api/employees/{project_id}/can-ask` (`{"members":[{project_id,name,kind,job,ready}]}`, PUT body `{"member_ids":[...]}`, 400 with a sentence on bad lists), `GET /api/employees/{project_id}/can-ask/options`, `GET /api/handoffs/trace/{job_id}` (`{root:{job_id,agent,status,spent_usd}, handoffs:[{id,parent_handoff_id,depth,from,to,kind,status,request_preview,cost_usd,send_back_of,created_at,ended_at,waited_on_approval}]}`, amounts are strings, 404 when not found). Approval views carry `chain: string[] | null`.
- The team plan owns a lead's Can ask list (plan 2): editing the list of an employee that leads a team is allowed, and the next approved team plan replaces it again; the editor says so for a lead.
- Collaborators: read-only view of Can ask (no editor), no trace of the owner's other agents beyond names already shown.
- A send-back is feedback for the member: a thumbs-down with the caller's "what to fix" as the note, `source="handoff"`; Level 8's always-ask rule treats `handoff` exactly like `caller` (`autonomy/decide.py` ~199). At most one feedback item per sent-back hand-off.
- Naming: "agent" in the workspace; "Delegate" in people-facing text; plain sentences; no ids, keys or URLs in text people see; Studio calls only relative `/api/*`.
- Studio look follows the redesign (`docs/superpowers/specs/2026-12-12-studio-redesign-design.md`); minor UX choices are pre-approved (list them in the report).
- Builder prompt and tools don't change in this plan (builder evals not needed; hash pins must stay).
- Copy (exact):
  - Role block title: `Can ask`; empty state: `It doesn't hand work to other agents.`; lead note: `This list comes from its team plan; approving a new team plan replaces it.`; not-ready tag: `Not deployed` (agent) / `Paused` (employee).
  - Work section header: `Asked by other agents`; run label: `Asked by {caller}`.
  - Approval chain line: `Asked by {chain joined with " → "}` (only when `chain` has 2+ names).
  - Trace title: `Hand-offs`; total line: `{n} hand-offs · ${total} in all`; send-back tag: `Sent back`; waited tag: `Waited for your approval`.

## Review Focus

1. **A member's run that was sent back twice** — two feedback items (one per send-back), never duplicated on retry or on a repeated poll; pinned in Task 1 (`test_send_back_feedback_once_per_handoff`).
2. **A trace whose member was deleted since** — names still show (from the trace response) as plain text; pinned in Task 6 (`gone member renders as text`).
3. **PUT rejects the list** (9 members, a task agent) — the editor shows the server's sentence and keeps the owner's unsaved selection; pinned in Task 4.
4. **A Delegate task with no hand-offs** — no empty "Hand-offs" section; pinned in Task 6.
5. **A collaborator opens the Role tab** — sees the list read-only, no options request is made; pinned in Task 4.

---

## Batches

- **Batch A:** Tasks 1–3 (backend: send-back feedback, test top-up, "Asked by" in the runs API; Studio data client).
- **Batch B:** Tasks 4–5 (Studio: Can ask block; Work "Asked by" and the approval chain).
- **Batch C:** Tasks 6–7 (Studio: trace view; docs, Level 9 built, full check).

---

### Task 1: A send-back is feedback for the member

**Files:**
- Modify: `services/zerolag/zerolag/feedback/models.py` (`SOURCES` += `"handoff"`; check constraint via migration), `services/zerolag/zerolag/autonomy/decide.py` (always-ask: `source in ("caller","handoff")`), `services/zerolag/zerolag/handoffs/tools.py` (send-back path), `services/zerolag/zerolag/handoffs/to_agent.py` (keep the agent's `run_id` in `result_json`)
- Create: `services/zerolag/zerolag/handoffs/feedback.py`, `services/zerolag/migrations/versions/0051_handoff_feedback.py` (source check constraint; `feedback_items.handoff_id` nullable, unique where set)
- Test: `services/zerolag/tests/test_handoff_feedback.py`

**Interfaces:**
- Produces: `async def record_send_back(app, db, handoff: Handoff, what_to_fix: str) -> str | None` — when a hand-off is sent back, add one `FeedbackItem(project_id=handoff.callee_project_id, owner_id, source="handoff", origin="handoff", run_id=<employee: the hand-off's job_id; agent: the agent run_id>, rating="down", content sealed {correction: what_to_fix, input: <the request>, userId: None}, handoff_id=handoff.id)`, reusing `feedback.store` helpers (`make_room`, `seal_content`) as `rate_run` does, then `sorter.start` after commit. Returns the item id, or `None` when one already exists for that hand-off (unique `handoff_id`). Called from the ask tool's send-back path after the new hand-off row is created.
- [ ] **Step 1:** Tests: `test_send_back_records_feedback_for_employee_member`, `test_send_back_records_feedback_for_agent_member` (run_id from the agent's reply), `test_send_back_feedback_once_per_handoff`, `test_handoff_feedback_always_asks` (decide's always-ask reason is set for an improvement learned from a `handoff` item), `test_first_ask_records_nothing`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS plus `tests/test_feedback*.py tests/test_autonomy_decide*.py tests/test_handoffs*.py`. **Step 5:** Commit `feat(handoffs): a sent-back answer is feedback for its member`.

### Task 2: A Can ask change tops up the lead's tests; "Asked by" in the runs API

**Files:**
- Modify: `services/zerolag/zerolag/handoffs/routes.py` (PUT can-ask), `services/zerolag/zerolag/autonomy/pools.py` (`top_up_handoff_case`), `services/zerolag/zerolag/employees/routes.py:224-292` (runs)
- Test: `services/zerolag/tests/test_can_ask_top_up.py`, additions to `tests/test_employees.py`

**Interfaces:**
- Produces:
  - `async def top_up_handoff_case(app, project_id: str, owner_id: str) -> None` (fire-and-forget like `after_plan_version`, same guards: saved templates, autonomy not off, the runs reserve slot): when the employee has a non-empty Can ask list and no saved Core case whose `recorded` includes an `ask_` tool, write 1 Core case with a recorded member answer that is wrong (the plan 2 wrong-answer ask), through the existing pool writer. PUT can-ask calls it after commit when the list changed.
  - Employee runs (`GET /api/employees/{id}` → `runs[]`): a run whose thread is a hand-off thread gets `handoff: {"from": <caller name>, "root_job_id": str}` and `title` without the "Asked by …: " prefix; `outside` stays false for those.
- [ ] Tests: `test_can_ask_change_tops_up_once`, `test_no_top_up_when_list_unchanged_or_off`, `test_runs_mark_handoff_runs`. Run → FAIL → implement → PASS (plus `tests/test_autonomy_pools*.py tests/test_handoffs_members.py`) → commit `feat(handoffs): Can ask changes add a hand-off test; runs say who asked`.

### Task 3: Studio data client

**Files:**
- Create: `apps/studio/lib/data/handoffs.ts` (re-exported from `lib/data/index.ts`)
- Modify: `apps/studio/lib/approvals.ts` (`chain?: string[] | null` on `Approval`), `apps/studio/lib/employees.ts` (`RoutineRun.handoff?: {from: string; root_job_id: string}`)
- Test: `apps/studio/tests/handoffs-data.test.ts`

**Interfaces:**
- Produces: types `CanAskMember {project_id; name; kind: "employee"|"agent"; job; ready}`, `HandoffTrace {root: {job_id; agent; status; spent_usd}; handoffs: TraceHandoff[]}`, `TraceHandoff {id; parent_handoff_id: string|null; depth; from; to; kind; status; request_preview; cost_usd; send_back_of: string|null; created_at; ended_at: string|null; waited_on_approval: boolean}`; functions `getCanAsk(id)`, `setCanAsk(id, memberIds)`, `getCanAskOptions(id)`, `getTrace(jobId)` (404 → `null`, other errors thrown), and pure helpers `traceTotal(t): string` (root spend + member costs, 2 decimals) and `traceTree(t): TraceNode[]` (children by `parent_handoff_id`, creation order).
- [ ] Tests for the helpers (`traceTotal`, `traceTree` with a send-back and depth 2) and the client paths (mocked `api`). Run `npm test -- handoffs-data` → FAIL → implement → PASS → commit `feat(studio): hand-off data client`.

### Task 4: The "Can ask" block on the Role tab

**Files:**
- Create: `apps/studio/components/studio/employee/can-ask.tsx`
- Modify: `apps/studio/components/studio/employee/role.tsx` (new `<Block>` after "App accounts it uses")
- Test: `apps/studio/tests/can-ask.test.tsx`

**Interfaces:**
- Produces: `CanAsk({projectId, isLead, canEdit})` — loads `getCanAsk`; lists members (name, kind word, job, not-ready tag); owner: "Add" opens a picker from `getCanAskOptions` (excluding listed ones; max 8 — the button disables at 8), remove per row, "Save" → `setCanAsk`, server sentence shown on error with the unsaved selection kept; lead note when `isLead`; collaborators: read-only, no options request. Pure `canAskView(state)` for rendering tests.
- [ ] Tests: renders members and tags; empty state copy; lead note; disables Add at 8; error keeps selection (Review Focus 3); collaborator read-only and no options call (Review Focus 5). Run → FAIL → implement → PASS → commit `feat(studio): edit who an AI employee can ask`.

### Task 5: "Asked by" in Work; the chain on approval cards

**Files:**
- Modify: `apps/studio/components/studio/employee/employee-chat.tsx` (`threadEntries`, `EmployeeThreadList` ~:69–:130; hand-off threads open read-only like outside ones), `apps/studio/lib/employees.ts` (label helper `askedBy(from)`), `apps/studio/components/studio/approvals/approval-card.tsx` (chain line under the title, compact and full)
- Test: `apps/studio/tests/asked-by.test.tsx`, additions to `apps/studio/tests/approvals.test.ts`

**Interfaces:**
- Produces: a Work section `Asked by other agents` listing hand-off runs labelled `Asked by {caller}`, read-only thread with a "Hand-offs" link to the trace of its root task (Task 6 renders it; until then link target `?trace={root_job_id}`); approval card line `Asked by A → B → C` when `chain.length >= 2`.
- [ ] Tests: section and label; read-only; chain line shown/hidden by length. Run → FAIL → implement → PASS → commit `feat(studio): show who asked and the approval chain`.

### Task 6: The trace view

**Files:**
- Create: `apps/studio/components/studio/handoff-trace.tsx`
- Modify: `apps/studio/components/studio/delegate/delegate-task.tsx` (a `Hand-offs` section below the result when the task's job has hand-offs), `apps/studio/components/studio/employee/employee-chat.tsx` (open the trace for `?trace=`)
- Test: `apps/studio/tests/handoff-trace.test.tsx`

**Interfaces:**
- Produces: `HandoffTrace({jobId})` — `getTrace`; renders nothing on `null` or no hand-offs (Review Focus 4); otherwise title, the total line, and the tree: each node "from → to", status, cost, request preview, `Sent back` and `Waited for your approval` tags, time; member names are plain text (the trace gives names only, so a deleted member still reads correctly; Review Focus 2). Pure `traceRows(trace)` for tests.
- [ ] Tests: tree order with depth 2 and a send-back; total line copy; nothing rendered with zero hand-offs; gone member renders as text. Run → FAIL → implement → PASS → commit `feat(studio): see every hand-off of a task`.

### Task 7: Docs — Level 9 is built; full check

**Files:**
- Modify: `docs/agent-builder-capability-levels.md` (first: Level 9 `Built (date)` in the table, heading `(built)`, a status line listing plans 1–3; Level 10 or "Build from your own AI tool" ordering untouched), `CLAUDE.md` (Levels 1–9 built, one line for Level 9; next per the levels doc), `README.md` (Level 9 sections: Studio parts), `apps/studio/lib/later-levels.ts` (comment), `services/zerolag/zerolag/builder/capabilities.py` only if a can-build line needs the Studio parts (no NOT_YET change; if `capability_text` changes, the builder evals must run — avoid changing it)
- [ ] Run `scripts/check` (py and ui) → PASS. Commit `docs: Level 9 is built`.
