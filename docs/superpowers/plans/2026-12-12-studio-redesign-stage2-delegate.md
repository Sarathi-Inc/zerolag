# Studio redesign, stage 2: Delegate — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Assistant becomes Delegate: one task at a time with no thread list, a plan that ticks, the OK inline, a result with numbered sources and its cost, replies within the task, and pointers from Home, the sidebar and ⌘K.

**Architecture:** Keep the Assistant's API and job runtime; add the few fields Delegate shows (task spend and timing, a plain summary of each tool step, sources on the final answer), and move Delegate's OKs and receipts to where the spec puts them (off the Approvals list, onto Home). The Studio gets a new `/delegate` page built from the existing message renderers, which AI employees' chat keeps using unchanged.

**Tech Stack:** FastAPI / SQLAlchemy async / pytest (`services/zerolag`); Next.js 16 / React 19 / Tailwind 4 / vitest / Playwright + axe (`apps/studio`, read `apps/studio/AGENTS.md`).

**Spec:** `docs/superpowers/specs/2026-12-12-studio-redesign-design.md` ("Delegate (replaces the Assistant)", the stage 2 line, "Backend additions", and "Calls made after the builder check"). Visual reference: `docs/superpowers/specs/assets/2026-12-12-studio-redesign-prototype.html`, its `#delegate` view (ready, running, OK, done, stopped).

## Global Constraints

- User-facing name is "Delegate"; code, routes under `/api/assistant`, tables and the `assistant` package keep their names.
- A Delegate task is one thread: replies (a clarifying answer, "make it shorter") go into the same thread; "New task" starts a new thread and clears the page. A task's spend is the sum of its jobs.
- No thread list anywhere in the Studio. Threads stay stored (memory items link to their source).
- Delegate's OKs are not listed on Approvals; Home's "Needs you" gets a row for them and the sidebar's Delegate dot turns amber.
- "Always allowed" for every agent, the Delegate identity included, is listed once on the Approvals page.
- Sources: only URLs that appeared in that job's own tool inputs or results are shown as links; any other cited source shows as plain text. Tool results stay untrusted data.
- Dropped controls (spec): no Attach, no per-task app picker, no "Email it to me", no "Save to Drive", no "Checked against your request".
- AI employees' chat (`components/studio/employee/employee-chat.tsx`) keeps working: it reuses `MessageView`, `AssistantComposerView` and `lib/assistant.ts`.
- Light and dark, 390px without horizontal scroll, no serious or critical axe violations. Errors are plain sentences.
- Testing order (user's choice in stage 1, kept): implementers run typecheck, lint, vitest and the focused pytest files; the full suites and all e2e run once in the last batch.

## Review Focus

1. A follow-up sent while a job is still running: the box is locked with "Working on it…" and Stop, never a silent 409 — Task 4 vitest `composer is locked while a job runs`.
2. A task whose job ended in error or was stopped: the page shows the plain sentence and "New task", the receipt does not claim "Done" — Task 3 vitest `receipt only for a finished job`.
3. A model citing a URL that no tool returned: it renders as plain text, never a link — Task 1 pytest `test_sources_drop_unseen_urls`.
4. Private tasks: no memory pointer, no "Correct this" (nothing is saved) — Task 4 vitest `private task hides memory actions`.
5. Old links `/assistant` and `/assistant/<thread>` (memory items, bookmarks) open the same task on `/delegate/<thread>` — Task 5 e2e.

---

## File map

| File | Responsibility |
|---|---|
| `services/zerolag/zerolag/assistant/routes.py` | Job and thread fields; `GET /api/assistant/jobs/{id}/steps` |
| `services/zerolag/zerolag/assistant/steps.py` (new) | Plain one-line summaries of tool steps |
| `services/zerolag/zerolag/assistant/sources.py` (new) | Validating sources against the job's own steps |
| `services/zerolag/zerolag/assistant/tools.py`, `prompt.py`, `employees/prompt.py` | `final_answer.sources`; citing in prompts |
| `services/zerolag/zerolag/connections/approval_routes.py` | Delegate OKs off the list; owner-wide "Always allowed" |
| `services/zerolag/zerolag/home/routes.py` | `delegate` need, `delegate_done` receipts, week count |
| `apps/studio/lib/delegate.ts` (new) | Delegate types, calls and pure task-state helpers |
| `apps/studio/app/(studio)/delegate/page.tsx`, `delegate/[task]/page.tsx` | Routes |
| `apps/studio/components/studio/delegate/*.tsx` (new) | `DelegateReady`, `DelegateTask`, `TaskPlan`, `TaskAsk`, `TaskResult`, `TaskReceipt`, `TaskRail`, `RunningPill` |
| `apps/studio/components/studio/approvals/always-allowed.tsx` (new) | One list on Approvals |
| sidebar, Home, palette, `lib/home.ts`, `lib/palette.ts`, `lib/assistant.ts` (`threadHref`) | Pointers |
| `apps/studio/e2e/mock-anthropic.mjs`, `e2e/delegate.spec.ts` (new) | A scripted Delegate run |

---

### Task 1: API — task spend, step summaries, numbered sources

**Files:**
- Modify: `services/zerolag/zerolag/assistant/routes.py`, `assistant/tools.py`, `assistant/prompt.py`, `employees/prompt.py`
- Create: `services/zerolag/zerolag/assistant/steps.py`, `assistant/sources.py`
- Test: `services/zerolag/tests/test_assistant_routes.py`, `tests/test_assistant_sources.py` (new), `tests/test_assistant_brain.py`

**Interfaces:**
- Produces:
  - `_job` adds `spent_usd: str` (2-decimal string), `active_seconds: float`, `started_at: str`, `ended_at: str | None` (ISO 8601).
  - `GET /threads/{id}` adds `spent_usd: str` = sum over the thread's jobs, `seconds: float` = sum of `active_seconds`, `jobs: int`.
  - `GET /api/assistant/jobs/{job_id}/steps` → `{"steps": [{"seq": int, "tool": str, "summary": str, "status": str, "at": str}]}`, tool steps only, owner-scoped (404 otherwise), oldest first.
  - `steps.summary(name: str, input: dict) -> str`: `web_search` → `Searched the web for “<query>”`; `read_page` → `Read <host>`; `browser_task` → `Used the browser: <goal ≤80 chars>`; app tools → `<App name>: <action words>` (reuse the action naming the approvals code uses); knowledge search → `Searched your knowledge for “<query>”`; memory tools → `Checked what it remembers`; anything else → the tool name in words. Built from inputs only, never from results.
  - `final_answer` input schema adds optional `sources: [{"title": str (1–200), "url": str (≤2000, optional)}]`, max 12 items. The `result` message body becomes `{text, sources?: [{n: int, title: str, url: str | None}]}`.
  - `sources.validate(cited: list[dict], seen_urls: set[str]) -> list[dict]` numbers from 1 and sets `url` to None when the URL (normalised: scheme+host+path, no fragment) is not in `seen_urls`; `seen_urls` is collected from the job's tool steps (web_search result URLs, read_page url/final_url, browser start_url).
- Prompts (Assistant and AI employees): one sentence each — cite with `[n]` markers in the text and list those sources in `final_answer.sources`; cite only pages and records you actually read.

- [ ] **Step 1: Write failing tests**:
  - `test_job_reports_spend_and_times` — a finished job's `_job` has `spent_usd == "0.04"`, `active_seconds`, `started_at`, `ended_at`.
  - `test_thread_spend_is_sum_of_jobs` — two jobs 0.02 and 0.03 → thread `spent_usd == "0.05"`, `jobs == 2`.
  - `test_steps_endpoint_summarises_tool_steps` — steps for web_search, read_page, an app tool and a model step → three items, summaries as above, model step absent; another owner's job → 404.
  - `test_sources_drop_unseen_urls` — cited `[{title:"A", url:"https://a.example/x"}, {title:"B", url:"https://evil.example"}]` with seen `{"https://a.example/x"}` → `[{n:1,…,url:"https://a.example/x"}, {n:2,…,url:None}]`.
  - `test_final_answer_stores_sources` (brain) — a scripted run whose final_answer cites a web_search result URL → the `result` message body carries `sources` with that URL linked.
  - `test_final_answer_without_sources_still_works` — body has no `sources` key.
- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_assistant_routes.py tests/test_assistant_sources.py tests/test_assistant_brain.py -q` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.** The steps route lives in `assistant/routes.py` under the same router (session-only). The final-answer path reads the job's steps to build `seen_urls` before posting `result`.
- [ ] **Step 4: Run** the same command plus `tests/test_employee*.py -q` (shared runtime) and `uv run ruff check services && uv run ruff format --check services` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(assistant): task spend and timing, step summaries, numbered sources`.

### Task 2: API — Delegate's OKs, receipts and one "Always allowed" list

**Files:**
- Modify: `services/zerolag/zerolag/connections/approval_routes.py`, `services/zerolag/zerolag/home/routes.py`
- Test: `services/zerolag/tests/test_approvals_routes.py`, `services/zerolag/tests/test_home_routes.py`

**Interfaces:**
- Produces:
  - `GET /api/approvals` and `GET /api/approvals/count` exclude approvals whose `agent_id` is the owner's Assistant project (`assistant/identity.py`, `kind == "assistant"`).
  - `GET /api/permissions` → `{"permissions": [{"agent_id": str, "agent_name": str, "app": str, "action": str, "created_at": str}]}` for every agent of the owner, the Assistant included (its `agent_name` is "Delegate"); revoking keeps using `DELETE /api/agents/{agent_id}/permissions/{app}/{action}`.
  - Home `needs` gains `{"kind": "delegate", "count": n}` (pending approvals of the Assistant), placed after `approvals`.
  - Home `feed` gains `{"kind": "delegate_done", "at", "thread_id", "title"}` — one row per Assistant thread whose latest job finished (`done`) since yesterday, at that job's `ended_at`. Other feed rows get `thread_id: null, title: null`.
  - Home `week.jobs_done` = AI employees' done jobs + Delegate tasks (distinct Assistant threads with a `done` job ending this week).
  - The feed's `approval_*` rows for the Assistant name it "Delegate".

- [ ] **Step 1: Write failing tests**: `test_list_and_count_skip_delegate_approvals`; `test_permissions_lists_every_agent_including_delegate`; `test_permissions_owner_scoped`; home `test_needs_has_delegate_row`; `test_feed_has_one_receipt_per_delegate_task` (two jobs on one thread → one row, at the later `ended_at`; an errored latest job → no receipt); `test_week_counts_delegate_tasks`.
- [ ] **Step 2: Run** `uv run pytest tests/test_approvals_routes.py tests/test_home_routes.py -q` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.** One helper `assistant_project_id(db, owner_id) -> str | None` (reuse `identity.py` if it has one). Keep the feed one SQL union with the two new nullable columns.
- [ ] **Step 4: Run** the same plus ruff — Expected: PASS.
- [ ] **Step 5: Commit** `feat(api): Delegate's OKs leave the Approvals list; receipts and one Always allowed list`.

### Task 3: `lib/delegate.ts`

**Files:**
- Create: `apps/studio/lib/delegate.ts`
- Modify: `apps/studio/lib/assistant.ts` (`threadHref` → `/delegate/<id>`), `apps/studio/lib/home.ts` (types and wording for `delegate` and `delegate_done`), `apps/studio/lib/approvals.ts` (`listAllPermissions`)
- Test: `apps/studio/tests/delegate.test.ts` (new), `tests/home.test.ts`, `tests/memory.test.tsx` (thread link)

**Interfaces:**
- Consumes: Task 1 and Task 2 shapes.
- Produces (`lib/delegate.ts`):
  - `type TaskSummary = { spent_usd: string; seconds: number; jobs: number }`; `type StepSummary = { seq: number; tool: string; summary: string; status: string; at: string }`; `type Source = { n: number; title: string; url: string | null }`.
  - `getSteps(jobId: string): Promise<StepSummary[]>`.
  - `planView(msgs: Msg[]): { steps: { text: string; state: "done" | "now" | "todo" }[] } | null` — from the latest `plan` and later `progress` messages; when the latest job is `done`, every step is `done`.
  - `receipt(job: Job | null, task: TaskSummary, msgs: Msg[]): { seconds: number; steps: number; sources: number; spent: string } | null` — non-null only when the latest job's status is `done`.
  - `taskStatus(job: Job | null, pendingOk: boolean): "idle" | "working" | "waiting" | "done" | "stopped" | "error"`.
  - `lastSeen` helpers backed by `localStorage` key `zl-delegate-seen` (`markSeen(threadId, at)`, `unseenFinished(threads, seen)`), safe when storage throws.
  - `lib/home.ts`: `needLink({kind:"delegate",count})` → title `"Delegate is waiting for your OK"`, cta `"Open"`, href `"/delegate"`; `feedText({kind:"delegate_done", title})` → `"Delegate finished “<title>”."`, `feedHref` → `/delegate/<thread_id>`.
- [ ] **Step 1: Write failing vitest cases** for each function above, including: `planView` marks steps before the current progress step `done` and after it `todo`; `receipt only for a finished job` (stopped/error/running → null); `taskStatus` is `waiting` when a pending OK exists; `unseenFinished` ignores threads seen after they ended; `needLink`/`feedText` copy exactly as above; `threadHref("t9") === "/delegate/t9"`.
- [ ] **Step 2: Run** `npx vitest run tests/delegate.test.ts tests/home.test.ts tests/memory.test.tsx` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same plus `npm run typecheck && npm run lint` — PASS.
- [ ] **Step 5: Commit** `feat(studio): Delegate's data and task state`.

### Task 4: The Delegate page

**Files:**
- Create: `apps/studio/app/(studio)/delegate/page.tsx`, `delegate/[task]/page.tsx`, `components/studio/delegate/delegate-ready.tsx`, `delegate-task.tsx`, `task-plan.tsx`, `task-ask.tsx`, `task-result.tsx`, `task-receipt.tsx`, `task-rail.tsx`, `running-pill.tsx`
- Delete: `app/(studio)/assistant/` pages, `components/studio/assistant/chat.tsx` (`EmptyState`, `ThreadList`, `AssistantChat`), `assistant/permissions.tsx` — after a grep shows nothing else imports them; keep `message-view.tsx`, `composer-view.tsx`.
- Modify: `apps/studio/next.config.ts` (redirects `/assistant` → `/delegate`, `/assistant/:thread` → `/delegate/:thread`)
- Test: `apps/studio/tests/delegate-page.test.tsx` (new), `tests/assistant.test.tsx` (drop cases for deleted components; keep `MessageView`/composer cases)

Behaviour (prototype `#delegate`; copy from there unless noted):
- **Ready** (`/delegate`): eyebrow "Delegate"; h1 "Hand it over. *Consider it done.*"; lede "Describe the result you want. Zerolag plans the work, uses your apps, the web and a browser, and asks before anything is sent, paid for or deleted. You get the finished work, and how it got there."; one large box (Enter sends, Shift+Enter new line); a "Private" switch under it ("Private: nothing from this task is remembered"); the pointer line "Uses your connected apps, the web and a browser · Connections · Remembers N things about you · Memory" (N = active memories; hidden when memory is off); four example cards that fill the box (generic copy, no company names: a meeting brief from emails and the web, overdue invoices with drafted reminders for your OK, a competitor pricing comparison, what's waiting on you in a chat channel); "What happens when you hand something over" (three columns); the line "**No chat history.** Each task starts clean and is cleared when you start the next. A receipt goes to Home, and what it learns about you stays in Memory." `RunningPill` above the box when a task is running, waiting, or finished-and-unseen: "Still working on <title>" / "Waiting for your OK on <title>" / "Finished: <title>", linking to `/delegate/<id>`.
- **Task** (`/delegate/<thread>`): eyebrow "Delegate · working|waiting for you|done|stopped"; the first user message as the h1; Stop (while active) and "New task" (otherwise). Left: `TaskPlan` (ticks from `planView`; each done step lists that job's `getSteps` summaries in mono), then the conversation in order — follow-up user messages, `progress` lines, `TaskAsk` for each `approval` message (deep-ink card wrapping `<ApprovalCard id compact />` with the eyebrow "Needs your OK"), `RunDetail` for `browser`, `MemoryMessage`, the employee card ("Make it an AI employee"), `TaskResult` for each `result` (Markdown with `[n]` turned into numbered chips that scroll to the source; the numbered source list with links only where `url`; Copy; "Correct this" which saves the text to Memory through the existing add-memory call and shows "Saved to Memory"); `TaskReceipt` (deep-ink, after the latest `result` when the latest job is `done`: "Finished in <m min s s>", steps, sources, model spend). Below: "Ask for a change" — `AssistantComposerView` locked while a job runs, placeholder "Ask for a change, or answer its question…". Right: `TaskRail` with Live (elapsed from `seconds`, model spend, status chip) and "What it used" (distinct apps and tools from the step summaries), and a "Memory" pointer (hidden for private tasks). Polling as `AssistantChat` did (every 2 s while active) plus steps refresh when progress changes.
- Errors and stops: the job's error sentence or "Stopped. Nothing else was sent." with "New task".
- Private task: no Memory pointer, no "Correct this".

- [ ] **Step 1: Write failing vitest** (`delegate-page.test.tsx`, React Testing Library as `tests/assistant.test.tsx` does): ready view shows the h1, four examples (clicking fills the box), the no-history line, the private switch; `composer is locked while a job runs`; a `result` with sources renders numbered chips and links only for sources with `url`; `receipt only for a finished job`; `private task hides memory actions`; the pill text for each state.
- [ ] **Step 2: Run** `npx vitest run tests/delegate-page.test.tsx tests/assistant.test.tsx` — FAIL.
- [ ] **Step 3: Implement**; reuse `MessageView` pieces where they fit rather than copying them.
- [ ] **Step 4: Run** the same plus `npm run typecheck && npm run lint && npm test` — PASS.
- [ ] **Step 5: Commit** `feat(studio): Delegate — one task, start to finish, no history`.

### Task 5: Pointers, "Always allowed" on Approvals, and the name

**Files:**
- Modify: `components/studio/sidebar.tsx` (item "Delegate" → `/delegate` with a status dot: accent while working, amber when an OK waits, green when a finished task is unseen; from `listThreads` and the `delegate` need), `app/(studio)/home/page.tsx` ("Hand something over" → `/delegate`), `lib/palette.ts` and `components/studio/command-palette.tsx` (page "Delegate"; with a query the first item is `Delegate: “<query>”` which starts a thread and opens it, then "Make it a job"), `app/(studio)/approvals/page.tsx` (+ `components/studio/approvals/always-allowed.tsx` using `listAllPermissions`, grouped by agent, Revoke), user-facing "Assistant" text across `apps/studio` (grep; keep code identifiers), `CLAUDE.md` and `docs/agent-builder-capability-levels.md` (name the Assistant "Delegate" for people, note the code keeps `assistant`).
- Test: `tests/palette.test.ts`, `tests/home.test.ts`, `e2e/shell.spec.ts` (sidebar order now `Home, Delegate, Approvals, Agents, Knowledge, Memory, Connections`), `e2e/home.spec.ts` (href `/delegate`), `e2e/approvals*.spec.ts` or a new case in `global-pages.spec.ts` ("Always allowed" heading on /approvals).

- [ ] **Step 1: Update tests** as listed; add `paletteItems("brief me", agents)[0]` → `{ label: "Delegate: “brief me”", hint: "Do it now", delegate: "brief me" }` (extend `PaletteItem` with `delegate?: string`).
- [ ] **Step 2: Run** vitest — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `npm run typecheck && npm run lint && npm test` — PASS.
- [ ] **Step 5: Commit** `feat(studio): Delegate in the sidebar, Home and ⌘K; Always allowed lives on Approvals`.

### Task 6: A scripted Delegate run, and the full check

**Files:**
- Modify: `apps/studio/e2e/mock-anthropic.mjs` (a script matched on the Assistant system prompt plus the user text "Prepare a brief on the e2e topic": `share_plan` (3 steps) → `progress 1` → `web_search` → `progress 2` → `final_answer` citing the mock search's first result URL plus one invented URL; a follow-up "Make it shorter" → `final_answer` with shorter text). Set `ZEROLAG_SECRET_KEY` for the e2e API in `playwright.config.ts` if the runtime needs it (check).
- Create: `apps/studio/e2e/delegate.spec.ts`
- Test: everything.

- [ ] **Step 1: Write** `delegate.spec.ts`: ready view a11y (light, dark) and no horizontal scroll at 390px; typing the scripted task → URL `/delegate/ath_…`, plan steps tick to done, the step summary "Searched the web for …" shows, the result shows chip `1` linked to the search URL and chip `2` as plain text, the receipt shows "Finished in"; "Make it shorter" sends into the same URL and a second result appears; "New task" returns to `/delegate` with an empty box; Home's feed shows "Delegate finished “…”." linking to the task; `/assistant/<id>` redirects to `/delegate/<id>`; the sidebar Delegate item is current on `/delegate`.
- [ ] **Step 2: Run** `npx playwright test e2e/delegate.spec.ts` and fix until it passes.
- [ ] **Step 3: Run everything:** from the repo root `scripts/check ui`, `scripts/check py` (the three `templates/task/tests/durability/test_replay_corpus.py` failures are pre-existing on main — report, don't fix), then `cd apps/studio && npx playwright test`. Fix failures: a spec asserting the old Assistant page or copy is updated; a failure from new code gets the code fixed. Never delete a test unless its feature was removed in this stage, and list every deletion.
- [ ] **Step 4: Commit** in logical pieces, e.g. `test(studio): a scripted Delegate run end to end`.
