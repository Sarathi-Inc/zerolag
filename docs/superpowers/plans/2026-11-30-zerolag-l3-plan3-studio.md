# Zerolag Level 3, plan 3 — Studio for long-running agents — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** People can plan, test, watch, stop, deploy and review long-running (`task`) agents in Zerolag Agent Studio.

**Architecture:**
- **Next.js Studio (`apps/studio/`)** calls only relative `/api/*`. Read `apps/studio/AGENTS.md` first: this Next.js differs from training data.
- **API:** plan 2 built the API. The new endpoints are listed per task below; read the service code for the exact JSON.
- **Live progress:** read from the preview SSE route with `fetch` and a stream reader. Reconnect with `Last-Event-ID`. Don't use `EventSource`, because auth is cookie-based and same-origin, and the stream needs resumable reads.
- **Tests:**
  - Unit tests: Vitest in `apps/studio/tests/`.
  - e2e: Playwright in `apps/studio/e2e/`. It runs the real API with `ZEROLAG_RUNTIME=inprocess` and the mock model in `e2e/mock-anthropic.mjs`.

**Tech Stack:** Next.js (this repo's version), React, TypeScript, Tailwind, the existing Studio components, Vitest, Playwright.

**Spec:** `docs/superpowers/specs/2026-11-29-zerolag-level3-design.md` §6.12 (and §6.7, the budget warning).

## Global Constraints

- **Copy and design.**
  - "Zerolag" in user text.
  - "AI employees" on entry screens only. Inside an agent it is "agent" (CLAUDE.md naming).
  - Plain, short sentences. Errors never show keys, URLs or headers.
  - Reuse the existing components and design tokens; no new UI libraries.
  - Minor UI/UX choices are pre-approved, but list them in the report.
- **Endpoints (plan 2):**
  - **Preview:**
    - `POST/GET /api/projects/{id}/preview/tasks`
    - `GET /preview/tasks/{task_id}`, `/items`, `/events` (SSE)
    - `POST /preview/tasks/{task_id}/cancel`
    - `POST /preview/restart`
  - **Activity:** `GET /api/projects/{id}/tasks` and `/tasks/{task_id}`.
  - **Deploy:** the deploy response field `webhookSecret` (shown once), and `POST /api/projects/{id}/deployment/webhook-secret`.
  - **Build:** `POST /api/projects/{id}/rebuild-template`. The build summary carries `templateVersion` / `latestTemplateVersion`.
  - **Usage:** `/api/usage/today` returns `agent_spent_usd` and `agent_cap_usd`.
- **Rules from plan 2:**
  - Preview tasks are capped at 15 minutes by the server. The form shows "Test tasks stop after 15 minutes."
  - The webhook secret is shown once.
  - After rotation, point people to the deployment status, since rotation redeploys.
- **Live progress panel content:**
  - the plan checklist from `plan` events;
  - the latest note;
  - "137 of 200 items" from `item_done` events;
  - tool steps from `tool_call` events, with `marker` events filtered out;
  - cost and time against the limits.
- **Budget warning:** shown when a task's cost limit is more than what is left of today's agent share: "Today's remaining agent budget is $X, so this task may stop early."
- **Checks:** `scripts/check ui` and the Playwright suite (`cd apps/studio && npx playwright test`) must pass.
- **Commits:** Conventional Commits ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`, on branch `feat/l3-studio`.

## Review Focus

1. **The stream drops mid-task** (network blip, preview restart). The panel reconnects with `Last-Event-ID` and doesn't duplicate steps. Pinned in Task 2.
2. **The person leaves the Test tab while a task runs.** The stream is aborted, with no leaked reader. Coming back shows the task's current state. Pinned in Task 2.
3. **A chat or io agent** shows none of the task UI anywhere: Test, Activity, Deploy, plan. Pinned in Tasks 2–5.
4. **A huge batch result** (1,000 items). The result table pages through the items; it never renders all of them at once. Pinned in Task 2.
5. **The webhook secret.** It is visible only right after the first deploy or a rotation, and never again after a reload. Pinned in Task 4.

---

### Task 1: Data layer and plan panel

**Files:**
- Modify: `apps/studio/lib/data/types.ts`, `preview.ts`, `activity.ts`, `deploy.ts`, `versions.ts` (or wherever builds live), `index.ts`, `components/studio/prd-panel.tsx`
- Test: `apps/studio/tests/*.test.ts`

**Interfaces:**
- **Types:** `Task`, `TaskEvent`, `TaskItem`, `TaskPlan` (`shape`, `limits`, `concurrency`, `itemConcurrency`, `summary`), `TaskLimits`. Mirror the API JSON exactly.
- **Preview:**
  - `startPreviewTask(id, body)`, `listPreviewTasks(id)`, `getPreviewTask(id, taskId)`, `listPreviewTaskItems(id, taskId, cursor)`, `cancelPreviewTask(id, taskId)`, `restartPreview(id)`
  - `streamPreviewTaskEvents(id, taskId, { lastEventId, signal, onEvent }) -> Promise<"ended" | "dropped">`: a fetch stream SSE parser. It skips `marker` events and `:` comments.
- **Activity:** `listProjectTasks(id, { cursor, status })`, `getProjectTask(id, taskId)`
- **Deploy:** `rotateWebhookSecret(id)`
- **Build:** `rebuildOnLatestTemplate(id)`
- **Plan words:** `taskWords(plan)`, a TypeScript mirror of `services/zerolag/zerolag/builder/prd.py task_words`, with exactly the same strings.
- **Plan panel:** the panel shows the task lines under a "Long task" heading. It appears only when `prd.template === "task"`.

- [ ] **Step 1: Write the failing tests.**
  - The SSE parser: multi-line data, comments, partial chunks across reads, `id` tracking, and `marker` filtering.
  - `taskWords` for research, batch and batch+summary. Use the exact strings from the Python tests.
  - The plan panel renders the task lines for a task plan and nothing for a chat plan.
- [ ] **Step 2: Run them and check they fail.** Run: `cd apps/studio && npx vitest run`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** run `scripts/check ui`. Expected: passed.
- [ ] **Step 5: Commit** with `feat(studio): data layer and plan panel for long-running agents`.

### Task 2: The Test tab for task agents

**Files:**
- Create: `components/studio/task-test.tsx` (form, progress panel, result), plus helpers as needed
- Modify: `components/studio/project-test.tsx`, which switches to `TaskTest` when the agent's template is `task`
- Test: `tests/*.test.ts(x)`, `e2e/task-agent.spec.ts`, `e2e/mock-anthropic.mjs` (script a task agent)

**Behaviour:**
- **Form:**
  - Research: the job text.
  - Batch: items, one per line or a JSON array; a parse error is a plain sentence.
  - Optional limits: lower only.
  - "Test tasks stop after 15 minutes."
  - The budget warning (Global Constraints).
- **Start:** starts the preview session if needed, then `startPreviewTask`.
- **Progress panel:** live via `streamPreviewTaskEvents`. On `dropped` it reconnects with the last id, with backoff up to 5 tries, and then shows "Lost the live view. Refresh to see the latest." (Review Focus 1). It also polls `getPreviewTask` every 5 s for usage and status.
- **Buttons:**
  - **Stop** calls `cancelPreviewTask`.
  - **Simulate a restart** calls `restartPreview`. The panel keeps the same task and reconnects.
- **Result:**
  - Research: the report, rendered with the existing rich-text/citation components so sources show as links.
  - Batch: a table of items paged 50 at a time through `listPreviewTaskItems` (Review Focus 4), with failed items' sentences, and the summary if there is one.
- **Leaving the tab** aborts the stream through `AbortController` (Review Focus 2). Coming back lists recent preview tasks and reattaches to a running one.
- **Chat and io agents** keep today's Test tab unchanged (Review Focus 3).

- [ ] **Step 1: Write the failing tests.**
  - Unit tests: reconnect logic and the item paging helper.
  - Mock-model support for a scripted task agent. The research run calls `update_plan`, `web_search`, `write_note`, then `finish`. The mock already fakes SearXNG.
  - e2e `task-agent.spec.ts`:
    - build a research task agent through the real builder flow, as tool-agent.spec does;
    - start a task in the Test tab, see the checklist and notes appear live, see the report with a source link;
    - start a second task, press Stop, see "Cancelled";
    - start a third, press "Simulate a restart", and see it finish.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** run `scripts/check ui` and `npx playwright test e2e/task-agent.spec.ts e2e/test-tab.spec.ts`. Expected: pass.
- [ ] **Step 5: Commit** with `feat(studio): test long-running agents with live progress, stop and restart`.

### Task 3: Activity for task agents

**Files:**
- Modify: `components/studio/project-activity.tsx` (plus a task-row/detail component)
- Test: unit tests, `e2e/activity.spec.ts` (extend)

**Behaviour:**
- For `task` agents, Activity lists tasks with status, duration, cost and tool calls.
- A task's detail shows:
  - a timeline from its events: status changes, plan, notes, tool calls with ok/failed, items done;
  - its first 100 items;
  - the result.
- Chat and io agents keep their runs list unchanged.

- [ ] **Steps (TDD):** unit test the timeline mapping from event types. e2e: after Task 2's flow, Activity shows the task and its timeline. Then `scripts/check ui`, then commit with `feat(studio): long-running tasks in Activity`.

### Task 4: Deploy tab for task agents

**Files:**
- Modify: `components/studio/project-deploy.tsx`, `components/studio/deploy-snippets.ts`
- Test: unit tests, `e2e/deploy-tab.spec.ts` (extend)

**Behaviour:**
- **Snippets:** for `task` agents, show curl snippets for start, poll, stream (with `Last-Event-ID`) and cancel, against the public URL.
- **Webhook secret on first deploy:** show `webhookSecret` once, with copy, next to the API key. It is held only in component state and never stored or refetched (Review Focus 5).
- **Rotate:** a "Rotate webhook secret" button confirms first, then calls `rotateWebhookSecret` and shows the new secret once. Then: "The agent restarts with the new secret. Check its status above."
- **Verify snippet:** a 10-line Python verify snippet, the same as the template README's.
- **Task notes:** MCP tools (`start_task`, `get_task`, `cancel_task`) and A2A notes (streaming and push).
- **Chat and io agents:** the Deploy tab is unchanged.

- [ ] **Steps (TDD):** unit test the snippets for task agents. e2e:
  - deploy a task agent; the secret is shown once;
  - reload; the secret is gone;
  - rotate; a new secret is shown;
  - the curl start snippet works against the e2e API (the public base URL points at the API).

  Then `scripts/check ui`, then commit with `feat(studio): deploy long-running agents with webhook secrets`.

### Task 5: Rebuild on the latest template, and the budget line

**Files:**
- Modify: `components/studio/project-versions.tsx` (or the overview/header where build status lives)
- Test: unit tests, e2e (extend versions/agent spec)

**Behaviour:**
- **When to show it:** when `templateVersion !== latestTemplateVersion`, the Versions tab shows "Rebuild on the latest template" with the template versions.
- **Clicking it:**
  - calls `rebuildOnLatestTemplate`;
  - shows the API's `warning` ("Tasks still running will be stopped.") when there is one;
  - follows the build's progress with the existing build progress component.
  - A 409 shows its sentence.
- **Usage:** the existing "Deployed agents: $X of $Y today" line is unchanged.

- [ ] **Steps (TDD):** a unit test for when the button shows. An e2e test that seeds or uses an agent with an old stamp (`chat@1`), sees the button, rebuilds and sees it disappear. Then `scripts/check ui`, then commit with `feat(studio): rebuild an agent on the latest template`.

### Task 6: Full suite and docs

- [ ] Run `scripts/check` (everything) and `cd apps/studio && npx playwright test` (the whole suite). Fix anything red.
- [ ] README: a short "In Studio" paragraph in the long-running agents section: the Test tab panel, Stop, Simulate a restart, Activity, the Deploy tab secret, Rebuild.
- [ ] Commit with `docs: Studio for long-running agents`.
