# Agent Builder

Starting fresh.

The previous system (a declarative-spec agent platform: gateway, engine, workers, chat builder, connectors, UI, Helm chart; phases 1–18) is archived at the tag [`v1-spec-platform`](https://github.com/Sarathi-Inc/agent-builder/tree/v1-spec-platform), with its full history.

## Run locally with Docker

```bash
cp .env.example .env                        # then set ANTHROPIC_API_KEY (the builder uses Claude)
docker compose -p zerolag up -d --build     # Postgres, the Zerolag API (:8000) and Zerolag Agent Studio (:3000)
curl localhost:8000/health                  # {"status":"ok"}
```

Open http://localhost:3000. The API container applies database migrations on start.
`.env` is read at run time and never copied into an image. Interactive API docs:
http://localhost:8000/docs. Stop with `docker compose -p zerolag down` (add `-v` to also
delete the database).

## Zerolag Agent Studio

The web app in `apps/studio` (Next.js). It only calls relative `/api/*` URLs; Next rewrites
them to the Zerolag API (`API_URL`, default `http://localhost:8000`; in Docker `http://api:8000`,
baked in at build time), so the session cookie stays same-origin.

### Try the real builder

With `ANTHROPIC_API_KEY` in `.env` and the stack running:

1. Sign up at http://localhost:3000/sign-up.
2. On Home, describe an agent (or pick a template), e.g. "Build an agent that answers
   questions about our refund policy: 30 days, unused items, receipt needed."
3. The builder (Claude Sonnet, through Zerolag's metered gateway) asks a few questions,
   then shows the plan. Ask for changes in the composer to get v2, v3…; approve when it's right.
4. Agents lists it as Approved.

Each builder turn is a few real model calls (a few cents) and counts toward the daily spend
cap. Building, testing and deploying the approved agent arrive in the next update.

### What Level 1 covers, and what's beyond it

Level 1 builds chat agents and one-shot input → output agents, each driven by one prompt and a
set of rules. Ask for more (Gmail, documents, schedules…) and the builder says "I can't build that
yet", lists what it can build, and offers the closest Level 1 version. `GET /api/capabilities`
is the source of truth. Not yet:

| Feature | Arrives in |
| --- | --- |
| Tools and web search | Level 2 |
| Long-running tasks | Level 3 |
| Documents and knowledge | Level 4 |
| App integrations (Gmail, Slack…), schedules and approvals | Level 5 |
| Memory across conversations | Level 6 |
| Learning from feedback | Level 7 |
| Teams of agents | Level 8 |
| Finding new skills on its own | Level 9 |
| Voice agents | a later release |

In the app, those areas (an agent's Knowledge, Tools, Browser, Skills, Memory and Schedule tabs,
and Integrations) show a "coming in a later level" panel. The other agent pages (test, activity,
versions, deploy, usage) still show sample data until later plans wire them.

### Develop and test the app

```bash
cd apps/studio && npm install
npm run dev                          # http://localhost:3000, against an API on :8000
npm run lint && npm run typecheck
npm test                             # vitest
npm run e2e                          # Playwright: desktop, tablet and mobile
```

`npm run e2e` starts three servers of its own and never reuses running ones:

| Port | Server |
| --- | --- |
| 4010 | `e2e/mock-anthropic.mjs`: a scripted stand-in for the Anthropic Messages API |
| 8100 | the Zerolag API on its own database `zerolag_e2e` (created if missing), pointed at the mock |
| 3100 | Next dev, rewriting `/api/*` to :8100 |

So e2e runs make no real model calls and never touch the Docker stack. Postgres must be up
(`docker compose -p zerolag up -d postgres`). The full-route sweep (axe, console errors, overflow)
writes screenshots of every route, 3 viewports, light and dark, to `apps/studio/screens/`
(git-ignored).

## Develop

**Zerolag** has accounts, a model catalog, and a metering model gateway: agents call it in Anthropic Messages format and it routes each call to Claude or another provider by the `model` name (Level 1, foundation).

Prerequisites: Docker and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env              # then fill in ANTHROPIC_API_KEY
docker compose -p zerolag up -d postgres
uv sync
uv run --package zerolag alembic -c services/zerolag/alembic.ini upgrade head
uv run --package zerolag uvicorn zerolag.app:create_app --factory --reload
```

Tests (no network; they use a mocked upstream and the `zerolag_test` database):

```bash
uv run --package zerolag pytest services/zerolag/tests -q
uv run ruff check .
```

The test database is created by `deploy/postgres/init.sql` only on a fresh volume. If it is missing, run `docker compose down -v` (this wipes the local `zerolag` data) to recreate it, or `createdb zerolag_test`.

Live smoke tests (opt-in; real calls: one Haiku call through the proxy, well under $0.01,
plus an in-scope and an out-of-scope builder turn, a few cents):

```bash
ZEROLAG_LIVE=1 uv run --package zerolag pytest services/zerolag/tests -m live -v
```

### Using the gateway with the Anthropic SDK

Sign up (the session cookie is saved to `cookies.txt`), then create a model token with that cookie. The `zlm_` token in the reply is shown once:

```bash
curl -s -c cookies.txt -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"a-long-password"}' \
  http://localhost:8000/api/auth/signup
curl -s -b cookies.txt -H 'Content-Type: application/json' -d '{"name":"dev"}' \
  http://localhost:8000/api/model-tokens
```

Use `/api/auth/login` with the same body (and `-c cookies.txt`) if the account already exists. Then:

```python
import anthropic

client = anthropic.Anthropic(
    base_url="http://localhost:8000/gateway",
    api_key="zlm_...",
)
client.messages.create(model="claude-haiku-5-5", max_tokens=16,
                       messages=[{"role": "user", "content": "Say ok"}])
```

The gateway lives at `/gateway/v1/messages` (SDK `base_url`: `http://localhost:8000/gateway`). The path names the API format, not a provider — the `model` field picks the provider. The older `/proxy/anthropic` path still works as an alias.

Haiku and Sonnet only for Claude; Opus is restricted and refused. Today's spend: `GET /api/usage/today`.

### Using other models

Model ids are `provider/name` (for example `openai/gpt-6-luna`); bare Claude names such as `claude-haiku-5-5` still work. `GET /api/models` shows which models are available. To add OpenAI, or another provider, put its key (`OPENAI_API_KEY`) in `.env`, then run `docker compose -p zerolag up -d --build`.

```python
client.messages.create(model="openai/gpt-6-luna", max_tokens=16,
                       messages=[{"role": "user", "content": "Say ok"}])
```

Moonshot, Qwen and Groq models ship disabled until their prices are verified. Claude-only features that another model cannot honour are refused with a 400 `invalid_request_error`. When a provider reports no token counts, Zerolag records an estimated usage and flags it as estimated.

### Known limits

Every in-flight call passes the daily-cap and agent-RPM checks before any of them is recorded. N parallel calls can therefore overshoot the cap by up to N calls' cost, and the RPM limit is not enforced within a parallel burst. A per-owner reservation is planned for a later level.
