# Zerolag — Level 1–2 hardening (design)

Date: 2026-11-29. Status: approved in conversation (user: "ok works, we can proceed").
Source: a neutral review of github.com/zeenie-ai/opencompany against Zerolag. Only the
changes that Levels 1–2 need are here; ideas for later levels are parked at the end.

## 1. Builder eval suite

Nothing measures whether the builder turns a requirement into the right plan. Each agent
has its own test cases, but a builder prompt or model change can make every plan worse
without a test failing.

- A YAML file of about 20 cases. Each case: an `id`, the person's first `prompt`, optional
  scripted `answers` to the builder's questions (used in order; after that the first
  offered option is picked), and `expect`.
- `expect` holds only checks that code can decide (no model judge):
  `outcome` (`plan` or `decline`), `template` (`chat`/`io`), `tools_include`,
  `tools_exclude`, `tools_exact`, `tier` (`small`/`standard`), `output_format`
  (`text`/`json`), `max_turns` (default 5). Every case also has a cost ceiling,
  `max_cost_usd` (default 0.15).
- A decline is the builder's fixed reply that starts "I can't build that yet." (the
  Level 1 rule). A case expecting `decline` passes only if no plan was made.
- Pass bar: at least 85% of cases pass **and** every `decline` case passes (declining
  beyond-level requests is a hard rule). The runner exits 1 below the bar.
- `--model` runs the suite with another builder model (any enabled catalog model; Opus
  and large-tier models stay disabled), so Haiku vs Sonnet is settled by evidence.
- `--build` also approves and builds the cases marked `build: true` and expects `ready`.
- It runs on demand, never in `check`: each run costs real money (about $1 for plans only).
  It uses its own database `zerolag_eval`, recreated each run, never the dev database.
- Each run writes a JSON report under `services/zerolag/evals/results/` (git-ignored).
  The first run's summary is committed as `services/zerolag/evals/BASELINE.md`.

## 2. Deployed agents get a share of the daily cap

Today one daily cap ($5 by default) covers everything an owner spends: builder turns,
builds, previews and deployed agents. A deployed agent serving public traffic can stay
under its per-minute limit and still use up the day, and the owner then can't build or
test until 00:00 UTC.

- New setting `agent_share_of_cap` (`ZEROLAG_AGENT_SHARE_OF_CAP`), default `0.60`,
  allowed range `0 < share <= 1`. `1` restores today's behaviour.
- Agent cap = `cap × share`, rounded to cents. With the defaults: $3.00 of $5.00.
- Spend from tokens with purpose `agent` (model and tool events) counts toward the
  agent cap. All spend still counts toward the total cap, which is checked first.
- So building always keeps at least `cap × (1 − share)` ($2.00 by default).
- Refusal for an agent call over its share (model and tool gateways, same text):
  "Today's spend limit for deployed agents ($3.00) is reached. It resets at 00:00 UTC."
- `GET /api/usage` (`today`) adds `agentSpentUsd` and `agentCapUsd`;
  `GET /api/usage/today` adds `agent_spent_usd` and `agent_cap_usd`.
- Studio Usage → Today shows one more line: "Deployed agents: $X of $Y today."

## 3. One local check command

No CI until 2026-12-01, so merges rest on local evidence. `scripts/check` runs, in order:
ruff check, ruff format --check, the service tests, the template tests, and Studio lint,
typecheck and unit tests. It stops at the first failure and says which step failed.
`scripts/check py` runs only the Python steps, `scripts/check ui` only Studio.

## 4. A short root CLAUDE.md

At most 300 lines: product and naming rules, the level rule, the self-hosted rule, the
model rules, the repo map, how to run and check, and the conventions that sessions keep
re-deriving. It points to docs instead of copying them.

## Parked for later levels (not in this work)

- L3: run state inside the agent package (not a central engine, so agents still run
  without Zerolag); async runs with status, stream, cancel and webhook; a Postgres job
  queue for builds and previews once there is more than one API process; stop/resume for
  deployed agents; template compatibility fixtures and re-render on upgrade when a
  version 2 skeleton ships.
- L2.x: a browser tool (local Chromium + browser-use, locked-down environment).
- L5: approvals as a paused run; OAuth for MCP servers.
- L7: storing ratings and corrections on runs (start a level or two before L7).
- L9 (multi-agent; numbered L8 before 2026-12-13): assign → submit → review hand-offs between agents.
- Any level: open or local models through named OpenAI-compatible endpoints.
- With teams/workspaces (added 2026-12-15): custom domains for deployed agents: a workspace
  subdomain (e.g. `acme.<zerolag domain>`, needs the domain, wildcard DNS and certificate) and/or
  the customer's own domain (`support.acme.com`: a CNAME to Zerolag, ownership check, automatic
  Let's Encrypt via Coolify's Traefik). The onboarding "Workspace URL" field was removed until then.
