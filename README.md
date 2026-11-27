# Agent Builder

Starting fresh.

The previous system (a declarative-spec agent platform: gateway, engine, workers, chat builder, connectors, UI, Helm chart; phases 1–18) is archived at the tag [`v1-spec-platform`](https://github.com/Sarathi-Inc/agent-builder/tree/v1-spec-platform), with its full history.

## Develop

**zerolag** is a metering Claude proxy with accounts and a model catalog (Level 1, foundation).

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
ZEROLAG_LIVE=1 uv run --package zerolag pytest -m live -v
```

### Using the proxy with the Anthropic SDK

Sign up, create a model token (`POST /api/model-tokens`, the `zlm_` token is shown once), then:

```python
import anthropic

client = anthropic.Anthropic(
    base_url="http://localhost:8000/proxy/anthropic",
    api_key="zlm_...",
)
client.messages.create(model="claude-haiku-5-5", max_tokens=16,
                       messages=[{"role": "user", "content": "Say ok"}])
```

Haiku and Sonnet only; Opus is restricted and refused. Today's spend: `GET /api/usage/today`.

### Known limits

Concurrent calls can each pass the daily-cap check before any of them is metered, so a user can overshoot the cap by about one call's cost.
