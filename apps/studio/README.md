# Zerolag Agent Studio

The Zerolag Agent Studio web app (Next.js, Tailwind, shadcn/ui). Screens read data only through
`lib/data/*`. Sign-in, the agents list, Home's recent agents and the creation conversation call the
Zerolag API (relative `/api/*`, rewritten by `next.config.ts` to `API_URL`). Every screen shows real data or an
honest empty state (no sample data): Usage (spend by day, model, agent and source against the
$5 daily cap, reset 00:00 UTC), Settings (model tokens: 1–60 character names, at most 10 active,
shown once, revocable), and each agent's Test, Deploy, Activity and Versions tabs. Activity reads
the deployed agent's run history (kept on its `zl-data-<slug>` volume) or else the test
session's. Level 1 is complete; Level 2 adds tools and web search. Features beyond Level 1 show a "coming in a later level"
panel whose levels come from `lib/later-levels.ts` (checked against `GET /api/capabilities` in e2e).

A tool agent's plan lists its tools in plain words ("Search the web", "Read web pages", "Fetch
public data", "Calculate exactly", "Know today's date and time zones"; `lib/data/tools.ts`), in a
**Tools** section of the plan panel; plans without tools don't show the section.

After you approve a plan, the draft page shows the real build: six stages, each test case's
result as it lands, then **Ready** (open the agent, whose overview lists the case results) or
**Needs attention** with the failing cases and **Try again**. See "How a build works" in the
[root README](../../README.md).

## Commands

```bash
npm install
npm run dev          # http://localhost:3000, against the API at API_URL (default http://localhost:8000)
npm run lint && npm run typecheck
npm test             # vitest: data layer
npm run e2e          # Playwright (desktop, tablet, mobile)
```

`npm run e2e` starts its own servers: the scripted Anthropic mock (`e2e/mock-anthropic.mjs`,
port 4010), the Zerolag API on the `zerolag_e2e` database (port 8100) and Next dev (port 3100). It
needs Postgres running (`docker compose -p zerolag up -d postgres` from the repo root) and makes no
real model calls. The mock also answers as SearXNG, so `e2e/tool-agent.spec.ts` builds a
research agent whose `web_search` runs through the real tool gateway offline. The full-route sweep writes screenshots to `screens/` (git-ignored).

## Docker

From the repo root, `docker compose -p zerolag up -d --build` serves the production build at
http://localhost:3000 next to the API (`API_URL=http://api:8000` is a build arg). To try the real
builder, put `ANTHROPIC_API_KEY` in the repo-root `.env`; see the [root README](../../README.md).
