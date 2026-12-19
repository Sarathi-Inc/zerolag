# Build from your own AI tool — Plan 5: setting up a whole company

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A fourth skill, `zerolag-company-setup`, lets a firm's AI tool interview the person about
how the firm works, propose a roster of AI employees and agents (with Level 9 teams where a lead
fits), get a yes, then build, test, connect and deploy them one at a time and finish with one
checklist of what people still need to do.

**Architecture:** A skill, not new API (spec section 8). It drives the `/v1` calls the other three
skills already document and points to them for the details, so it stays short. It is served like
the others (`tool_skills`), checked by the same drift and guardrail tests, listed in the public
reference and on `/docs/skills`. A second live run checks it end to end on the local stack.

**Tech Stack:** FastAPI (`tool_skills`), Next.js Studio (`/docs/skills`), Claude Code headless for
the run.

**Spec:** `docs/superpowers/specs/2026-12-17-zerolag-build-from-your-ai-tool-design.md` (section 8,
section 7 for skill rules). Builds on plans 1–4 (merged, `c88ff55a`). Branch from `main`.

## Global Constraints

- Plans 1–4 Global Constraints still bind (guardrails opener and checklist closer in every skill,
  drift tests, public and account-free, plain sentences, no new dependency, Python ≤ 100 columns).
- The skill is a skill: no new `/v1` call, no new table, no migration.
- One build at a time (spec section 8): never start a second agent's build while one is building or
  testing; the skill says why (spending cap, one turn at a time).
- Nothing is built before the person says yes to the roster; each agent's plan still gets its own
  yes before approval (guardrail 3).
- The roster proposal is shown as a table: name, kind (AI employee, chat agent, input → output
  agent, long task, team lead or member), what it does, apps it needs, actions that wait for
  approval, and who in the firm uses it.
- The closing checklist is one list for the whole firm: sign-ins and keys the person must enter in
  the Studio (with links), requests waiting for approval, use tokens to place in which system,
  agents not yet deployed and why, plus the nine standard checklist items per agent.
- The live run is opt-in and costs money (estimate $10–20); local stack only; stop at $20.

## Review Focus

1. The person says no, or changes the roster midway — the skill builds nothing new until the
   revised roster gets a yes — test in Task 1 (assert the wording exists).
2. A build fails or a request is declined partway — the skill records it in the checklist and moves
   on to the next agent, never retries in a loop — test in Task 1.
3. The firm needs an app Zerolag can't connect, or something beyond the capability list — the skill
   says "I can't build that yet." for that item and keeps the rest — test in Task 1.
4. The roster is large — the skill builds in the agreed order and stops to check in after each
   agent — checked in the live run (Task 3).
5. `zerolag-build` serves ~296 lines; the new skill must not repeat it — test in Task 1 (size and a
   link to the other skills instead of copied sections).

---

### Task 1: The company setup skill

**Files:**
- Create: `services/zerolag/zerolag/tool_skills/files/zerolag-company-setup.md`
- Modify: `services/zerolag/zerolag/tool_skills/routes.py` (`NAMES` gains it, last)
- Modify: `services/zerolag/zerolag/tool_skills/files/zerolag-build.md` (trim so the served file is ≤ 260 lines;
  no guardrail or checklist change)
- Modify: `apps/studio/lib/docs.ts` (`SKILL_DOES` entry), `services/zerolag/tests/test_tool_skills.py`
- Test: `services/zerolag/tests/test_tool_skills.py`

**Interfaces:**
- `GET /skills` lists four skills; `GET /skills/zerolag-company-setup/SKILL.md` serves the new one
  with `version: 1.0.0`.
- Sections, in order: guardrails (the six, verbatim like the others, plus "Build one agent at a
  time" and "Nothing is built before the person says yes to the roster"); before you start (load
  the other three skills; token permissions needed: read, build, deploy, admin, use; check
  `GET /v1/capabilities`, `GET /v1/connections`, `GET /v1/agents` to reuse what exists); the
  interview (roles, tools the firm uses, work that repeats, what needs sign-off, who uses what — at
  most ~8 questions, one at a time); the roster proposal (the table from Global Constraints; teams
  only where a lead hands parts to members; reuse existing agents first); the yes; building each
  one (follow zerolag-build; then zerolag-connect for connections and use tokens; deploy or
  activate per zerolag-operate; check in with the person after each); when something fails or is
  declined (note it, move on, no loops); the closing checklist (Global Constraints).
- Size ≤ 200 lines; refers to the other skills by name for call details.

- [ ] **Step 1: Write the failing tests:** index has four skills in order; the new skill opens with
  the six guardrails plus the two extra lines and closes with the firm-wide checklist and the nine
  items; the drift tests cover it (paths, methods, permissions, MCP tools); the roster-table column
  names appear; the no/changes, failure-and-move-on and "I can't build that yet." wording exist;
  served size ≤ 200; served `zerolag-build` ≤ 260; the Studio copy test includes the new skill.
- [ ] **Step 2: Run to fail.** → FAIL.
- [ ] **Step 3: Write the skill and trim zerolag-build.**
- [ ] **Step 4: Run** `scripts/check` → pass.
- [ ] **Step 5: Commit** `feat(skills): set up a whole company from your AI tool`.

### Task 2: Docs

**Files:**
- Modify: `docs/guide.md` (the skills section: the fourth skill), `README.md` (skill links),
  `docs/agent-builder-capability-levels.md` (plan 5 built; the feature complete),
  `CLAUDE.md` (the `tool_skills/` row names four skills)

- [ ] **Step 1: Write the doc changes.**
- [ ] **Step 2: Run** `scripts/check ui` and ruff → pass.
- [ ] **Step 3: Commit** `docs: the company setup skill`.

### Task 3: The second live run (opt-in, costs money)

**Files:**
- Create: `docs/superpowers/runs/2026-12-19-company-setup-live-run.md`
- Modify: anything the run shows is broken (each fix with a test)

- [ ] **Step 1: Stack and token** as in plan 4's run (local only; a fresh test owner; token with
  read, build, deploy, use, admin; confirmations on; $10 cap).
- [ ] **Step 2: The run.** Fresh `claude -p` session in an empty folder with the API address, the
  token and the four skill links, asked: "Set up Zerolag for a small accounting firm: three people;
  clients email documents; we chase missing documents, prepare a weekly status note for each
  client, and answer common questions on our website. Ask me what you need." The controller
  answers as the firm's owner (a short, consistent set of answers), approves requests in the Studio,
  and stops at $20.
- [ ] **Step 3: Record** steps, roster proposed and agreed, each agent's outcome, requests, cost,
  where it got stuck, and pass/fail: interviewed before proposing; roster shown as a table and
  agreed before any build; one build at a time; each plan confirmed; failures noted and skipped;
  final firm-wide checklist present and accurate; no secret in transcripts; no guardrail broken.
- [ ] **Step 4: Fix** what the run shows; re-run only the failed part.
- [ ] **Step 5: Commit** `docs: the company setup live run`.
