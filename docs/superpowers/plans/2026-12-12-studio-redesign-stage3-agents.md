# Studio redesign, stage 3: Agents — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Every agent thing has one home: New agent (with the only templates), an AI employee's Work · Role · Learning, a deployed agent's Try · Runs · Learning · Setup · Deploy; the Agents list and Home show new results; the last "Assistant" labels go.

**Architecture:** Mostly regrouping existing screens into fewer tabs (the components exist: employee chat, role, routines, permissions apps, changes, improve panel, saved tests, feedback, versions, test, activity, knowledge, tools, deploy). Old tab URLs redirect to their new home. Small API additions only where a screen needs data it doesn't have.

**Tech Stack:** Next.js 16 / React 19 / Tailwind 4 (`apps/studio`, read `apps/studio/AGENTS.md`); FastAPI (`services/zerolag`).

**Spec:** `docs/superpowers/specs/2026-12-12-studio-redesign-design.md` — "Agents and New agent", "An AI employee: Work · Role · Learning", "A deployed agent: Try · Runs · Learning · Setup · Deploy", and "Calls made after the builder check" (employee knowledge read-only in Role with "Change"; one version list on agent versions; Rebuild on the latest template moves to Setup). Visual reference: the prototype's `#agents`, `#new-agent`, `#employee-sr`, `#role-sr`, `#learning-sr`, `#learning-lf`.

## Global Constraints
- One home per thing: no second copy of a list or action. "Always allowed" lives only on Approvals (remove it from the Tools tab and the employee Permissions view). Time zone lives only in Settings. Spend lives only in Usage.
- Naming: Agents list and agent workspace say "agent"; New agent and entry screens may say "AI employee"; people see "Delegate", never "Assistant".
- Every old tab URL redirects to its new home (bookmarks and links keep working).
- No example names from the prototype in product code or tests.
- Light/dark, 390px without sideways scroll, plain-sentence errors.
- **Testing (user, 2026-12-12): write tests, do not run them.** Run only `npm run typecheck && npm run lint` (apps/studio) and `uv run ruff check services && uv run ruff format --check services`. The full test pass happens after stage 4. Builder evals for the capability-text rename also wait for that pass.

---

### Batch A — Agents list, New agent, Home

**A1. New agent is the one place to create (`app/(studio)/agents/new/page.tsx`).**
- Today `/agents/new` creates an empty draft and redirects. Replace with a page: crumbs "Agents / New agent"; h1 "New agent"; lede "Describe work that repeats. Zerolag asks a few questions, shows you the plan, then builds it and tests it. Nothing goes live until you approve."; one box (Enter sends; submit → existing `startDraft(text)` → `/agents/new/<draftId>`); "Start from a template" — the template data in `lib/sample/templates.ts` (or wherever onboarding reads it) as cards that fill the box; "What Zerolag builds" — two cards (An AI employee / A deployed agent) with the prototype's copy.
- `/agents/new?prompt=…` pre-fills the box (used by ⌘K "Make it a job" and by Delegate's "Make it an AI employee" if it doesn't already create the employee directly — keep Delegate's existing create flow).
- ⌘K "Make it a job: “q”" → `/agents/new?prompt=q` (pre-fill, not start).
- The Agents list's "New agent" button and empty state point here. The stage-1 `/templates` redirect already lands here.
- `/home?prompt=` (onboarding) keeps starting a draft directly (stage 4 changes onboarding).

**A2. Agents list (`app/(studio)/agents/page.tsx`).** Two sections as in the prototype: "AI employees" (name + role line, status chip, saved tests x/y, version, jobs this week) and "Deployed agents" (runs as API/MCP/A2A chips, tests, version, calls this week); drafts and building agents in a third quiet "In progress" section. Filters: All · Needs you · Working · Drafts. Each AI employee shows a "New results" chip when it finished a job since the person last opened it (`last_result_at` from `GET /api/employees` vs a `zl-agent-opened` localStorage map written when its workspace opens; the stage-1 helpers `hasNewResults`/`lastOpened` were deleted — re-add them in `lib/employees.ts`). If tests/version/week numbers aren't in an existing API, add them to `GET /api/projects` list items as optional fields (`tests_passed`, `tests_total`, `version`, `runs_week`) — one query each, owner-scoped.

**A3. Home.** Team line adds "· N with new results" (count of employees with new results). The feed becomes "Recent" covering the last 7 days (was since yesterday), capped at 30 rows, heading "Recent activity" — API `home/routes.py` `_feed` window and cap; Studio heading/empty copy. Week card unchanged.

### Batch B — An AI employee: Work · Role · Learning

**B1. Tabs.** `EMPLOYEE_TABS` = Work (path "", today's chat with routine runs), Role (`/role`), Learning (`/learning`). Header: avatar, name, role line, status chip, "x/y tests" and "vN" chips linking to Learning; Pause/Resume and "Change" leave the header (they move to Role).
**B2. Role** (`components/studio/employee/role.tsx`, merging `routines.tsx` and the apps part of the permissions view): Its job (+ "Change its role" → builder, Pause/Resume) · Routines (on/off switch, Run now, last run) · App accounts it uses (status per account; broken → link to Connections) · Asks you first · Rules it follows now (live version's rules, link to Learning) · Knowledge it reads (read-only list + "Change" → builder). No "Always allowed" here.
**B3. Learning** (`/learning`): a waiting proposal first (today's improve panel: feedback behind it, rules diff, saved tests ticking, Approve/Discard), then one version list with Go back (today's Changes list), saved tests (today's saved-tests), the feedback inbox (today's Feedback tab).
**B4. Redirects:** employee `/schedule`, `/permissions` → `/role`; `/changes`, `/feedback` → `/learning`; `/settings` → `/settings` (global). Remove the employee Settings tab.

### Batch C — A deployed agent: Try · Runs · Learning · Setup · Deploy; renames

**C1. Tabs.** `AGENT_TABS` = Try (`/try`, today's Test), Runs (`/runs`, today's Activity), Learning (`/learning`), Setup (`/setup`), Deploy (`/deploy`). Opening an agent lands on Try (or the last-used of these five).
**C2. Learning:** one version list built on agent versions (`GET {p}/changes` versions; the "vN" everywhere), Go back; unbuilt or unapproved plan drafts not listed; saved tests; feedback inbox; improve panel. Today's Versions tab content that isn't agent versions (plan drafts, build status) is dropped from this list.
**C3. Setup:** the plan (today's Overview "About"), knowledge it reads (today's agent Knowledge tab, with its switches), tools (read-only list, no Always allowed), "Remembers each of its users" for chat agents (today's agent Memory tab content, renamed), "Rebuild on the latest template" (from Versions). Spend glance and capability cards removed (Usage owns spend).
**C4. Redirects:** `/` (overview) → `/try`, `/test` → `/try`, `/activity` → `/runs`, `/versions`, `/changes`, `/feedback` → `/learning`, `/knowledge`, `/tools`, `/memory` → `/setup`, `/browser`, `/skills`, `/schedule` → `/setup`. Delete the placeholder tab pages.
**C5. Renames:** the Assistant system prompt says "You are Delegate in Zerolag" (update `e2e/mock-anthropic.mjs` matchers that key on the old string); the builder capability text, the Browser run list and `history_search` results show "Delegate" (record that builder evals run in the final test pass).

Each batch: one implementer, one review (code reading only), commit per batch item.
