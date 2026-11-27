# Zerolag Level 1 — Plan 5: Usage + history — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the last sample data with real data:
- the **Activity** tab shows each agent's real runs from its own run history;
- **Versions** shows the plan's real versions;
- **Usage** shows real spend and calls from the gateway's metering;
- **Settings → Model tokens** creates and revokes real `zlm_` tokens.

The "Prototype" tag is removed. That completes Level 1.

**Architecture:**
- **Spend:** comes from Zerolag's own `usage_events` table, which every gateway call writes. Each call is attributed through its token's purpose (builder/preview/agent/dev) and `agent_id` to a project.
- **Run history:** lives in each agent's own SQLite DB. Zerolag reads it server-side through the agent's `GET /v1/runs`, using the agent key it reads from the managed container's env (the existing `target.env`). Agent data persists across redeploys in a per-agent managed Docker volume.

**Spec:** `docs/superpowers/specs/2026-11-27-zerolag-l1-completion-design.md` §5 (Plan 5 row); `2026-11-27-zerolag-level1-design.md` §5.6 (run history fields), §5.11.

## Global Constraints

- **Product name:** **Zerolag**. Owner-scoped everywhere: another user → 404. Tests never touch the real Docker daemon.
- **Money:** amounts are shown in USD with 2 decimals (4 decimals under $0.01). Days are UTC. The daily cap resets 00:00 UTC.
- **Agent data volume:** the deployed container mounts the named volume `zl-data-<slug>` at `/agent/data`. The volume is labelled `zerolag.managed=true`, `zerolag.project`, `zerolag.owner`. It is created on first deploy, kept on redeploy and undeploy, and removed only by an explicit "Delete run history" action (not in Level 1 — never removed). Preview containers use no volume, so their history is ephemeral.
- **Activity source:** the deployed container if running; else the preview container if running; else an honest empty state: "Deploy or start a test session to see runs." with a note that test-session runs disappear when the session ends.
- **Runs are read through the existing server-side agent call helpers.** The key is never returned to the browser.
- **Model tokens:**
  - Only `dev` tokens are listed, created and revoked in Settings.
  - The plaintext is shown once (`zlm_…`).
  - Names are 1–60 characters.
  - At most 10 active dev tokens per user → 409 "You have 10 tokens — revoke one first."

## Review Focus

1. **Another user's project:** activity, usage, versions → 404. Test: Tasks 1, 2.
2. **An agent that returns malformed or huge run lists:** Zerolag validates and caps (≤ 100 per page, fields truncated to 4 KB each in the list view) → never 500. Test: Task 2.
3. **Usage with no events:** zeros and empty charts, no division by zero. Test: Task 1.
4. **A revoked dev token disappears from the list and stops working at once** (the commit-before-response fix from Plan 2 holds). Test: Task 3 e2e.

---

### Task 1: Usage API and versions API

**Files:**
- Create: `services/zerolag/zerolag/usage/summary.py`
- Modify: `usage/routes.py`, `builder/routes.py` (versions)
- Test: `tests/test_usage_summary.py`, `tests/test_versions_api.py`

**Interfaces:**
- `GET /api/usage?days=30` (1–90) returns:
  ```
  {today: {spentUsd, capUsd, resetsAt},
   daily: [{date, costUsd, calls}],
   byModel: [{modelId, label, costUsd, calls, inputTokens, outputTokens}],
   bySource: [{source, costUsd, calls}],
   byAgent: [{projectId, name, costUsd, calls}],
   totals: {costUsd, calls}}
  ```
  - `daily` has every day in the window, zero-filled.
  - `source` is one of builder, test, deployed, api: the token purposes builder, preview, agent and dev respectively.
  - `byAgent` attributes each call:
    - `agent` events → the AgentRuntime's project;
    - `preview` events → their project, via the token's name/agent field. Record the project id on preview tokens if not already: set `agent_id` = the AgentRuntime id at issue time;
    - builder calls (Plan 2/3 builder tokens carry no project) → "Building agents".
- `GET /api/projects/{id}/usage?days=30` → the same shape, limited to that project.
- `GET /api/projects/{id}/versions` → `[{version, createdAt, approvedAt, changed, build: {status, finishedAt, casesPassed, casesTotal} | null}]`, newest first.
- [ ] **Step 1: Write failing tests.** Zero-filled days; attribution by source and agent; empty usage; another user → 404; the versions list with build summaries.
- [ ] **Step 2: Implement.** Use SQL aggregates, no Python loops over all events.
- [ ] **Step 3: Run the suite and ruff.**
- [ ] **Step 4: Commit** `feat(usage): usage summary and plan versions API`.

### Task 2: Activity API and the per-agent data volume

**Files:**
- Modify: `runtime/target.py` (a `volumes` option on run; volume creation is managed-label only), `runtime/deploy.py` (mount `zl-data-<slug>`), `runtime/agents.py` (helper to call an agent's GET with its key)
- Create: `runtime/activity.py`
- Test: `tests/test_runtime_activity.py`, additions to the target tests

**Interfaces:**
- `GET /api/projects/{id}/runs?limit=20&cursor=` → `{source: "deployed"|"test"|null, runs: [{id, createdAt, status, input, output, model, inputTokens, outputTokens, latencyMs, error, conversationId}], nextCursor}`. It proxies the agent's `GET /v1/runs` with the agent key, then validates and truncates per Review Focus 2.
- `GET /api/projects/{id}/runs/{runId}` → the full run, untruncated up to 64 KB per field.
- The deployed container gets the volume at `/agent/data`. The template already stores SQLite there; check this.
- [ ] **Step 1: Write failing tests** (FakeTarget + in-process agent):
  - Runs appear after REST calls via the proxy.
  - The source picks deployed over test.
  - The empty state when neither is running.
  - Malformed JSON or a huge list from the agent → validated, no 500.
  - Another user → 404.
  - The volume is passed with labels.
  - Redeploy keeps the same volume name.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the suite and ruff.**
- [ ] **Step 4: Commit** `feat(runtime): agent activity from run history; persistent agent data`.

### Task 3: Studio — Usage, Settings tokens, Activity, Versions, no more sample data

**Files:**
- Modify: `app/(studio)/usage/page.tsx`, `app/(studio)/settings/page.tsx`, `app/(studio)/agents/[id]/{activity,versions}/page.tsx`, `lib/data/*`, the shell's Prototype tag, and agent overview cards
- Test: e2e `usage.spec.ts`, `settings-tokens.spec.ts`, `activity.spec.ts`; update the sweep

**Interfaces:**
- **Usage:**
  - Today's spend against the cap, with a bar and the reset time.
  - A 30-day daily chart.
  - Tables by model, by source (Building agents / Test sessions / Deployed agents / Your API tokens) and by agent.
  - Empty state.
  - Uses the existing chart component styles.
- **Settings → Model tokens:**
  - Lists dev tokens (name, created, last 4 characters, revoke).
  - Create (name) → dialog showing `zlm_…` once, with copy.
  - Revoke with a confirm dialog.
  - A snippet showing how to use it with the gateway (`base_url=http://localhost:8000/gateway`).
- **Activity tab (real projects):**
  - The source chip (Deployed agent / Test session), then the runs list: time, status, input preview, latency, tokens.
  - Clicking a run opens a detail panel.
  - "Load more" uses the cursor.
  - Empty state copy per Global Constraints.
- **Versions tab (real projects):** each plan version with its changed fields, approved and build status; the current one is marked.
- **Remove the "Prototype" tag** and any remaining sample data on screens reachable for real projects. The sample agent routes may stay for the UI kit/sweep but must not be linked from anywhere.
- [ ] **Step 1: Write failing e2e:**
  - Usage shows the spend from a builder conversation (mock);
  - creating a token shows it once, it appears in the list, it works against /gateway (curl from the test), revoking it removes it and the next call is 401;
  - Activity shows runs after REST calls to a deployed agent (in-process runtime);
  - Versions show v1/v2;
  - no "Prototype" text anywhere;
  - axe.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the full Playwright suite (3 projects), lint, typecheck and vitest.**
- [ ] **Step 4: Commit** `feat(studio): real usage, tokens, activity and versions; Prototype tag removed`.

### Task 4: Docker, docs, final checks

- [ ] **Step 1: Update the READMEs:** usage and costs, tokens, activity, data volumes, "Level 1 complete" with the capability list, and what Level 2 adds.
- [ ] **Step 2:** Run `docker compose -p zerolag up -d --build` and smoke-test via curl: /api/usage, /api/model-tokens and runs for a deployed agent.
- [ ] **Step 3: Run all suites plus the fresh-clone gate.** The controller runs the live deploy test once, extended to check activity shows the REST run.
- [ ] **Step 4: Commit** `chore: Level 1 docs; usage and activity smoke`.

## Done when

- At :3000, every screen a real user can reach shows real data or an honest empty state; no sample data; no Prototype tag.
- All suites, the fresh-clone gate and the live deploy test with activity pass.
