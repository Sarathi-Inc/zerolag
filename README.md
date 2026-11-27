# Agent Builder

Starting fresh.

The previous system (a declarative-spec agent platform: gateway, engine, workers, chat builder, connectors, UI, Helm chart; phases 1–18) is archived at the tag [`v1-spec-platform`](https://github.com/Sarathi-Inc/agent-builder/tree/v1-spec-platform), with its full history.

## Run locally with Docker

```bash
cp .env.example .env          # then set ANTHROPIC_API_KEY
docker compose up -d --build  # Postgres + the Zerolag API on http://localhost:8000
curl localhost:8000/health    # {"status":"ok"}
```

The API container applies database migrations on start. `.env` is read at run time
and never copied into the image. Interactive API docs: http://localhost:8000/docs.
Stop with `docker compose down` (add `-v` to also delete the database).

## Zerolag Agent Studio (UI prototype)

A clickable prototype of the Agent Studio web app in `apps/studio` (Next.js). It runs entirely on sample data and is **not wired to the Zerolag API yet**: nothing it shows or saves leaves the browser session.

```bash
cd apps/studio && npm install && npm run dev   # http://localhost:3000
```

Tests (from `apps/studio`):

```bash
npm test        # vitest: data layer
npm run e2e     # Playwright on its own server (port 3100): desktop, tablet and mobile; includes the full-route sweep (axe, console, overflow)
```

Or serve the production build beside the API:

```bash
docker compose up -d --build studio   # http://localhost:3000
```

Sweep screenshots (every route, 3 viewports, light and dark) are written to `apps/studio/screens/` (git-ignored) when `npm run e2e` runs.

## Develop

**Zerolag** has accounts, a model catalog, and a metering model gateway: agents call it in Anthropic Messages format and it routes each call to Claude or another provider by the `model` name (Level 1, foundation).

Prerequisites: Docker and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env              # then fill in ANTHROPIC_API_KEY
docker compose up -d postgres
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

Live smoke test (one real Haiku call through the proxy, costs well under $0.01):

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

Model ids are `provider/name` (for example `openai/gpt-6-luna`); bare Claude names such as `claude-haiku-5-5` still work. `GET /api/models` shows which models are available. To add OpenAI, or another provider, put its key (`OPENAI_API_KEY`) in `.env`, then run `docker compose up -d --build`.

```python
client.messages.create(model="openai/gpt-6-luna", max_tokens=16,
                       messages=[{"role": "user", "content": "Say ok"}])
```

Moonshot, Qwen and Groq models ship disabled until their prices are verified. Claude-only features that another model cannot honour are refused with a 400 `invalid_request_error`. When a provider reports no token counts, Zerolag records an estimated usage and flags it as estimated.

### Known limits

Every in-flight call passes the daily-cap and agent-RPM checks before any of them is recorded. N parallel calls can therefore overshoot the cap by up to N calls' cost, and the RPM limit is not enforced within a parallel burst. A per-owner reservation is planned for a later level.
