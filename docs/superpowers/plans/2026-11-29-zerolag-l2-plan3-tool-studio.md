# Zerolag Level 2 — Plan 3: Tools in Studio — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Studio shows what tool agents do.
- The Tools tab is real: the agent's tools, what each does, and its calls, errors and cost over the last 30 days.
- The Test tab and Activity show each run's tool steps with their sources.
- Usage shows the Tools source and a per-tool table.
- Build progress shows tool checks in plain words.

When this plan is done, Level 2 is complete.

**Architecture:**
- One new read API: `GET /api/projects/{id}/tools`, built from `tool_events` and the tool list of the version that is live.
- Everything else is Studio rendering of data the API already returns:
  - run `tool_calls` (preview runs, Activity `toolCalls`);
  - usage `bySource` (`tools`) and `byTool`;
  - build cases.

**Tech Stack:** existing (FastAPI, Next.js, vitest, Playwright).

**Spec:** `docs/superpowers/specs/2026-11-28-zerolag-level2-design.md` §6.7. Plan 2 is merged (`tool_calls` now carries `name, input, ok, error, provider, latency_ms, urls, called, cost_usd`).

## Global Constraints

- **Plain words for tools.** Use the existing Studio `toolWords` map, the same as the plan panel:
  - web_search: "Search the web"
  - read_page: "Read web pages"
  - fetch_json: "Fetch public data"
  - calculator: "Calculate exactly"
  - datetime_now: "Know today's date and time zones"
- **Step sentences** (Test tab and Activity, one line per call, in order). `<…>` marks a value. Inputs are truncated to 80 characters with "…".
  - web_search: `Searched "<query>" → <n> results` (n = number of urls), or `Searched "<query>" → no results`
  - read_page: `Read <host>`
  - fetch_json: `Fetched <host>`
  - calculator: `Calculated <expression>`
  - datetime_now: `Checked the time` (plus ` in <timezone>` when given)
  - A failed call (`ok:false`): the sentence followed by ` — <error>`, in the muted error style.
  - A refused call (`called:false`): `Skipped <words>: <error>`.
  - Sources: the urls appear under the step as links, opened with `rel="noopener noreferrer nofollow"` and `target="_blank"`, host shown, at most 5 with "+N more".
- **Tools tab** (`/agents/[id]/tools`):
  - **Which version:** it shows the tools of the **deployed** build if there is one, else the newest ready build, else the plan. A label says which: "Deployed version", "Latest build" or "From the plan (not built yet)".
  - **One row per tool:** the plain words, the registry description, and over the last 30 days: calls, errors, cost (formatted like Usage) and when it was last used ("never" when unused).
  - **Empty state:** "This agent doesn't use any tools."
  - **Footer:** "Every call goes through Zerolag's tool gateway, with limits of 10 calls per run and 120 per minute."
- **API** `GET /api/projects/{id}/tools` (owner only; 404 for another user's project):
  - `{"source": "deployed"|"build"|"plan", "tools": [{"name", "words", "description", "calls", "errors", "costUsd", "lastUsedAt": iso|null}]}`
  - **Counting:** over 30 days of `tool_events` for tokens of this project.
    - An error is any status other than `ok`.
    - Calls to tools outside the list (refused 403s) are not shown.
- **Browser tab:** it stays a later-release panel. It adds the line: "Reading web pages is available now under Tools."
- **Build progress:** each case shows its tool checks in words.
  - "Uses Search the web"
  - "Doesn't use Calculate exactly"
  - "Cites a source it found"
  - "Uses at most 3 tools"
  - A failed check shows the runner's failure sentence.
- **Usage:**
  - the source chart and legend include "Tools", the same source key the API uses;
  - a "By tool" table (tool in plain words, calls, cost), shown when `byTool` is non-empty.
- **No real model or network calls in default tests.** The e2e uses the existing mock.

## Review Focus

1. **A tool result URL like `javascript:alert(1)` or a 5,000-character URL.** Only http(s) URLs become links; anything else shows as plain text. Display is truncated. Test: Task 2.
2. **A run with 10 refused calls and no urls.** It renders the Skipped lines without crashing, and the layout stays usable. Test: Task 2.
3. **Another user's project id on `/api/projects/{id}/tools`.** Returns 404 and leaks no counts. Test: Task 1.
4. **A redeploy with fewer tools.** The Tools tab shows the deployed version's tools, not the old ones. Calls made earlier to a removed tool are not listed. Test: Task 1.
5. **Old runs without `called`/`cost_usd`/`urls`.** They render as `called:true`, with no cost and no sources. Test: Task 2.

---

### Task 1: Per-agent tools API

**Files:**
- Create: `services/zerolag/zerolag/tools/agent_stats.py` (router)
- Modify: `app.py` (include the router)
- Test: `tests/test_tools_agent_stats.py`

**Interfaces:**
- Produces the API in Global Constraints.
- "Which version" uses `runtime.agents.tools_of(build)` and the deployment record.
- The 30-day window ends at `now`; rows come from `ToolEvent` joined to `ModelToken` on the project.
- [ ] **Step 1: Write the failing tests.** Cover:
  - each source (deployed / build / plan);
  - counts, errors, cost and lastUsedAt;
  - events older than 30 days excluded;
  - other users' projects → 404;
  - the redeploy-with-fewer-tools case;
  - `words` and `description` from the registry.
- [ ] **Step 2: Run them; see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite on your own test DB; run ruff.**
- [ ] **Step 5: Commit** `feat(tools): per-agent tool stats`.

### Task 2: Studio — Tools tab, tool steps, Usage, build progress, Browser line

**Files:**
- Modify:
  - `apps/studio/app/(studio)/agents/[id]/tools/page.tsx`
  - `browser/page.tsx`
  - `components/studio/project-test.tsx`
  - `project-activity.tsx` (run detail)
  - `tool-execution.tsx` (reuse or extend it for the step lines)
  - `build-progress.tsx`
  - `app/(studio)/usage/page.tsx`
  - `usage-chart.tsx`
  - `lib/data/*` (types + fetchers)
  - `e2e/mock-anthropic.mjs` (only if needed)
- Create: `lib/tool-steps.ts` (pure sentence builder)
- Test: `lib/tool-steps.test.ts`, and an e2e spec extension in `e2e/tool-agent.spec.ts` (Tools tab rows, a Test-tab step line with a source link, an Activity tool step, the Usage "By tool" table).

**Interfaces:**
- `toolStep(call): {text: string, tone: "ok"|"error"|"skipped", sources: {href: string, host: string}[], more: number}`, following Global Constraints exactly.
- [ ] **Step 1: Write the failing unit tests for `toolStep`.** Cover every sentence, truncation, the Review Focus 1, 2 and 5 inputs, and http(s)-only links.
- [ ] **Step 2: Run them; see them fail.**
- [ ] **Step 3: Implement `toolStep`, then the pages.** Keep the existing Studio look: same cards, chips and spacing.
- [ ] **Step 4: Run vitest, typecheck and lint, then Playwright (desktop) for tool-agent, test-tab, activity, later-level and sweep, one at a time.**
- [ ] **Step 5: Commit** `feat(studio): tool steps, the Tools tab and tool usage`.

### Task 3: Docs and the Docker check

- [ ] **Step 1: Update the README sections** for tool agents in Studio: what the Tools tab shows, tool steps, Usage by tool.
- [ ] **Step 2: The controller rebuilds the `api` and `studio` containers.** At :3000, open the live research agent from Plan 2:
  - the Tools tab lists its 3 tools with counts;
  - a Test-tab run shows step lines with sources;
  - Activity shows the steps;
  - Usage shows Tools.
- [ ] **Step 3: Commit** `docs: tools in Studio`.

## Done when

All suites and the fresh-clone gate pass, and the Docker check in Task 3 passes. Level 2 is then complete.
