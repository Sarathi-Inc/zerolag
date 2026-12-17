# Developing Zerolag

For working on Zerolag's own code. To just use Zerolag, the [README](../README.md) is all you
need; [guide.md](guide.md) explains each feature. [CONTRIBUTING.md](../CONTRIBUTING.md) has the
rules for pull requests.

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/) (Python 3.12 is installed by uv) and
Node 22.12 or newer for the Studio.

```bash
cp .env.example .env                              # ANTHROPIC_API_KEY, ZEROLAG_SECRET_KEY
docker compose -p zerolag up -d postgres testdb   # dev database (:5432) and test database (:5433)
uv sync
(cd apps/studio && npm install)
```

Run the API from source, with reload:

```bash
uv run --package zerolag alembic -c services/zerolag/alembic.ini upgrade head
uv run --package zerolag uvicorn zerolag.app:create_app --factory --reload
```

An API started this way can't run agents: **Test and Deploy need the compose stack**
(`docker compose -p zerolag up -d --build`), whose `api` container is on the `zerolag_agents`
network that compose makes, where agents are reached by container name. Web search doesn't work
either: SearXNG has no host port, so set `TAVILY_API_KEY` or use the compose stack. Uploaded
knowledge files go to `data/knowledge/` (git-ignored).

The Studio (`apps/studio`, see "The Studio" below) runs with `npm run dev` against an API
on :8000.

## The Studio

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

So e2e runs make no real model calls and never touch the Docker stack. The mock also stands
in for SearXNG (`GET /search`; the e2e API has `ZEROLAG_SEARXNG_URL=http://localhost:4010` and
an empty `TAVILY_API_KEY`), so a tool agent's `web_search` goes through the real tool gateway
without leaving the machine (`e2e/tool-agent.spec.ts`). Postgres must be up
(`docker compose -p zerolag up -d postgres`). The full-route sweep (axe, console errors, overflow)
writes screenshots of every route, 3 viewports, light and dark, to `apps/studio/screens/`
(git-ignored).

## Checks and tests

```bash
scripts/check        # everything: ruff, service, knowledge, ontology and template tests, Studio lint, typecheck and tests
scripts/check py     # the Python half
scripts/check ui     # the Studio half
```

- Service tests run on the `testdb` container (port 5433, data in memory) with 8 workers. Each
  work tree gets its own `zerolag_test_<id>` database, so several runs can go at once.
- Knowledge and ontology tests use `zerolag_knowledge_test` on the dev Postgres (port 5432),
  created on demand. Tests that need the downloaded document and embedding models are skipped
  unless `ZEROLAG_KNOWLEDGE_SLOW=1`.
- Template tests (`uv run pytest templates -q`) are the slowest step, several minutes.
- One service test file on its own: `cd services/zerolag && uv run pytest tests/test_x.py -q`. Plain
  `pytest` uses the `zerolag_test` database on port 5432, one test at a time; set
  `ZEROLAG_TEST_DATABASE_URL` to use another.

The dev Postgres creates `zerolag_test`, `zerolag_eval`, `zerolag_knowledge_test` and
`zerolag_dbos` from `deploy/postgres/init.sql`, but only on a fresh volume (`zerolag_dbos` and
`zerolag_knowledge_test` are also created on demand). If your volume is older and `zerolag_test`
or `zerolag_eval` is missing, create it, for example
`docker compose -p zerolag exec -T postgres createdb -U zerolag zerolag_eval`, or wipe the volume
with `docker compose -p zerolag down -v` (this deletes your local data).

Live tests (opt-in; real calls: one Haiku call through the proxy, well under $0.01, an in-scope
and an out-of-scope builder turn, a few cents, and one full build of the refund agent, under
$0.25); the deploy test below additionally needs the Docker stack up:

```bash
docker compose -p zerolag exec -T postgres createdb -U zerolag zerolag_live
ZEROLAG_LIVE=1 ZEROLAG_TEST_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_live \
  uv run --package zerolag pytest services/zerolag/tests -m live -v
```

The deploy live test (`test_live_deploy_refund_agent`: build, deploy, REST, MCP, A2A, undeploy; under
$0.25) drives the running Docker stack at `http://localhost:8000` (so the agent container reaches
the gateway at `api:8000`) and needs `ZEROLAG_DOCKER=1` as well as `ZEROLAG_LIVE=1`. So do
`test_live_tools` (the tool gateway against real SearXNG and public pages; no model calls) and
`test_live_build_research_agent` (a research agent: the plan has `web_search` and `read_page`,
every case passes, a Test-session run answers with a URL, Activity shows its tool calls; under
$0.50). `test_live_build_task_agents` (a research and a batch agent: run a task on each in the
Try tab, simulate a restart mid-task and check it resumes, Runs lists the tasks, Usage shows
their spend; under $2) needs both too.

Give live runs their own database (`ZEROLAG_TEST_DATABASE_URL`, as above) so they never share
`zerolag_test` with a default run going on at the same time.

## Using the gateway with the Anthropic SDK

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
client.messages.create(
    model="claude-haiku-5-5", max_tokens=16, messages=[{"role": "user", "content": "Say ok"}]
)
```

The gateway lives at `/gateway/v1/messages` (SDK `base_url`: `http://localhost:8000/gateway`). The path names the API format, not a provider — the `model` field picks the provider. The older `/proxy/anthropic` path still works as an alias.

Haiku and Sonnet only for Claude; Opus is restricted and refused. Today's spend: `GET /api/usage/today`.

## Using other models

Model ids are `provider/name` (for example `openai/gpt-6-luna`); bare Claude names such as `claude-haiku-5-5` still work. `GET /api/models` shows which models are available. To add OpenAI, or another provider, put its key (`OPENAI_API_KEY`) in `.env`, then run `docker compose -p zerolag up -d --build`.

```python
client.messages.create(
    model="openai/gpt-6-luna", max_tokens=16, messages=[{"role": "user", "content": "Say ok"}]
)
```

Moonshot, Qwen and Groq models ship disabled until their prices are verified. Claude-only features that another model cannot honour are refused with a 400 `invalid_request_error`. When a provider reports no token counts, Zerolag records an estimated usage and flags it as estimated.

## Tools (Level 2)

Agents can call five tools through Zerolag's tool gateway, `POST /tools/{name}`. Every call is
metered and counts toward the same daily cap as model calls.

| Tool | Input | Returns |
| --- | --- | --- |
| `web_search` | `query` (1–400 chars), `num_results` (1–10, default 5) | `results` (`title`, `url`, `snippet`); the reply's `provider` says who answered |
| `read_page` | `url` | `url`, `final_url`, `title`, `text`, `truncated` |
| `fetch_json` | `url`, optional `query` (flat string/number/boolean values) | `status`, `json` |
| `calculator` | `expression` (up to 200 chars) | `result` |
| `datetime_now` | optional `timezone` (IANA name), or `convert` (`time`, `from`, `to`) | `now`, `timezone` or `converted`, `timezone` |

Limits (for most agents; long-running agents get more, see "Long-running agents" in [guide.md](guide.md#long-running-agents-level-3)): 10 tool calls per run (a run is the `X-Zerolag-Run-Id` header, 1–64 characters of
`A-Za-z0-9_-`; without it each call is its own run), 120 calls per minute (per agent for agent tokens, per token for dev and
preview tokens), 20 seconds per call. `read_page` fetches at most 5 MB and returns at most 100 KB of text; `fetch_json`
accepts at most 256 KB; at most 3 redirects are followed. Past a limit the gateway answers 429,
and when the daily cap is reached it says "You've reached your daily spending limit of $X. It
renews at 00:00 IST on 16 Dec (in 3 h 12 m)." (a deployed agent over its share gets "Deployed agents
have used their share of today's limit ($X). It renews at ..." instead).

Safety rules, in plain words:

- **Public addresses only.** Zerolag opens only http/https on ports 80 and 443, and refuses
  localhost, private networks, link-local, cloud-metadata and similar addresses, names without a
  dot, and `.local`/`.internal`/`.localhost` names. Every DNS answer and every redirect hop is
  checked, and the connection goes to the address that was checked. A refused address gives
  "That address isn't public, so Zerolag won't open it."
- **Read-only.** The tools only read: no POST, no logins, no cookies.
- **Page text is data.** What a page or search result says is returned as data for the agent to
  read. It is never an instruction to Zerolag.

A tool failure is a normal reply: HTTP 200 with `ok: false` and a plain `error` sentence. HTTP
errors are only for auth (401), an unknown tool (404), a tool the token may not use (403), bad
input (422), a request body over 64 KB (413, "That request is too large.") and limits (429). A `dev` token (from Settings) may call every tool.

**Search.** `web_search` uses SearXNG, which runs in the compose stack (internal only, no key,
free). Tavily is an optional paid fallback: set `TAVILY_API_KEY` in `.env`, then
`docker compose -p zerolag up -d --build`. It is used only when SearXNG fails, times out or finds
nothing. With no key and SearXNG down you get "Web search isn't available right now." A Tavily
search costs `ZEROLAG_TAVILY_COST_USD` (default `0.008`, i.e. $0.008 per search, from Tavily's
pricing page, checked 2026-11-28).

Call a tool with a dev token (see "Using the gateway with the Anthropic SDK" for creating one):

```bash
curl -s -H "Authorization: Bearer zlm_..." -H 'X-Zerolag-Run-Id: my-run-1' \
  -H 'Content-Type: application/json' -d '{"query":"open source agent builder"}' \
  http://localhost:8000/tools/web_search
# {"ok":true,"result":{"results":[...]},"provider":"searxng","cost_usd":0.0,"latency_ms":...}
```

**Costs.** SearXNG, `read_page`, `fetch_json`, `calculator` and `datetime_now` cost $0; only a
Tavily fallback search has a cost. Tool calls appear on the Usage page as the **Tools** source
(and in `GET /api/usage` as `bySource` `tools`, with a per-tool `byTool` list).

## Known limits

Every in-flight call passes the daily-cap and agent-RPM checks before any of them is recorded. N parallel calls can therefore overshoot the cap by up to N calls' cost, and the RPM limit is not enforced within a parallel burst. A per-owner reservation is planned for a later level.

Tool calls: the per-minute and per-run limits hold under bursts (each admitted call is counted before the next is checked). The daily cap can still be overshot by the cost of Tavily searches that are in flight when it is reached. A Tavily reply with 0 usable results is recorded at $0, though Tavily may bill it.
