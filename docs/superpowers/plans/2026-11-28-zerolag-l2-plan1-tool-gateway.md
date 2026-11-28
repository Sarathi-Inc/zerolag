# Zerolag Level 2 — Plan 1: Tool gateway + library — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Zerolag can run five built-in tools for agents through `POST /tools/{name}`: `web_search` (SearXNG by default, Tavily as fallback), `read_page`, `fetch_json`, `calculator`, `datetime_now`. Every call is safe (public addresses only), limited, metered against the owner's daily cap, and recorded.

**Architecture:**
- A `tools` package in `services/zerolag` holds a registry of tool definitions.
- A shared, dependency-light `public_fetch` module covers safe outbound HTTP: DNS checked, IP pinned, redirects re-checked, size caps. It is written so Plan 2 can copy it into agent packages.
- Search providers sit behind one interface.
- A gateway route authenticates with the existing `zlm_` model tokens, mirroring the model gateway's check order.
- SearXNG runs as a compose service on the internal network.

**Tech Stack:** existing (FastAPI, SQLAlchemy/Alembic, httpx). New: `trafilatura` (Apache-2.0) for page text; SearXNG (AGPL-3.0) as a separate container (not linked into our code).

**Spec:** `docs/superpowers/specs/2026-11-28-zerolag-level2-design.md` (§6.1–6.4, §6.9).

## Global Constraints

- **Tools and shapes, exact:**
  - `web_search{query: str 1–400 chars, num_results: int 1–10 = 5}` → `{results: [{title, url, snippet}], provider: "searxng"|"tavily"}`
  - `read_page{url}` → `{url, final_url, title, text, truncated: bool}`
  - `fetch_json{url, query?: {str: str|int|float|bool}}` → `{status: int, json}`
  - `calculator{expression: str ≤ 200 chars}` → `{result: number}`
  - `datetime_now{timezone?: IANA str, convert?: {time: ISO-8601, from: IANA, to: IANA}}` → `{now, timezone}` or `{converted, timezone}`
- **Gateway response:** `{ok: bool, result?: object, error?: str, provider?: str, cost_usd: number, latency_ms: int}`. Tool failures are `ok: false` with a plain `error` sentence and **HTTP 200**. HTTP errors are only for auth (401), unknown tool (404), tool not allowed (403), bad input (422), per-run limit, per-minute limit and daily cap (429).
- **Limits:**
  - 10 tool calls per run, counted by token + the `X-Zerolag-Run-Id` header (1–64 characters `[A-Za-z0-9_-]`; missing → each call is its own run);
  - 120 tool calls per minute per agent, separate from the model gateway's 60/min;
  - 20 s per call;
  - `read_page`: fetch ≤ 5 MB, text ≤ 100 KB;
  - `fetch_json`: ≤ 256 KB;
  - ≤ 3 redirects.
- **Daily cap:** model plus tool spend together (`usage_events` + `tool_events`) against `daily_cap_usd`. When reached, every tool call → 429 "You've reached today's spend limit of $X. It resets at 00:00 UTC." (same sentence as the model gateway).
- **Allowed tools:**
  - `model_tokens.tools` is a JSON list or null (migration 0009);
  - `dev` tokens may call every tool;
  - `builder` tokens may call none;
  - `preview`/`agent` tokens may call only the tools in their list (null → none);
  - Plan 2 sets the list when tokens are issued.
- **Public destinations only:**
  - http/https, ports 80/443 only;
  - every DNS answer is checked; a request is refused if any resolved address is private, loopback, link-local, multicast, reserved, CGNAT (100.64/10), metadata (169.254.169.254, fd00:ec2::254), unspecified, or an IPv4-mapped equivalent;
  - the connection goes to the checked IP, with SNI and Host set to the name;
  - hostnames without a dot, `localhost`, and names ending `.local`, `.internal` or `.localhost` are refused;
  - every redirect hop is re-checked;
  - the error sentence is "That address isn't public, so Zerolag won't open it."
- **Costs:** `searxng`, `calculator`, `datetime_now`, `read_page` and `fetch_json` cost $0. Tavily: `ZEROLAG_TAVILY_COST_USD` (default `0.008`, verify against Tavily's pricing page at implementation time and note the source in the README).
- **Search:**
  - `ZEROLAG_SEARXNG_URL` defaults to `http://searxng:8080`;
  - Tavily is used only if `TAVILY_API_KEY` is set **and** SearXNG errored, timed out or returned 0 results;
  - if neither is available, `ok: false` "Web search isn't available right now.";
  - the result records the provider that answered.
- **Privacy:** provider keys never appear in responses, logs or `tool_events`.
- **No real network in default tests:** providers and DNS are faked; one opt-in live test (`-m live`) runs SearXNG plus a real public page.

## Review Focus

1. **DNS rebinding:** a name that resolves public on the check and private on connect → refused. The pinned-IP connect makes the second resolution irrelevant. Test: Task 2.
2. **A redirect to a private address** (for example `http://public.example → http://169.254.169.254/`) → refused at the hop. Test: Task 2.
3. **Huge or endless pages** (`Content-Length` missing, a streamed body bigger than 5 MB, a slow trickle) → stopped at 5 MB or 20 s, with `truncated` or a plain error, never a hang. Test: Task 2.
4. **A token reused across runs to bypass the per-run limit** (no run id header) → each call counts as its own run, but the per-minute limit (120) still applies. Test: Task 4.
5. **Calculator abuse:** `9**9**9`, `10**1000`, deep nesting, names or attributes → a plain error, quickly. The evaluator caps exponent and result size. Test: Task 1.

---

## File structure

```
services/zerolag/zerolag/tools/__init__.py
services/zerolag/zerolag/tools/registry.py     ToolDef, REGISTRY, input validation
services/zerolag/zerolag/tools/calc.py         safe arithmetic evaluator
services/zerolag/zerolag/tools/clock.py        datetime_now
services/zerolag/zerolag/tools/public_fetch.py safe outbound HTTP (copyable into agent packages in Plan 2: stdlib + httpx only)
services/zerolag/zerolag/tools/web.py          read_page, fetch_json
services/zerolag/zerolag/tools/search.py       SearchProvider, SearxngProvider, TavilyProvider, search_with_fallback
services/zerolag/zerolag/tools/models.py       ToolEvent ORM
services/zerolag/zerolag/tools/routes.py       POST /tools/{name}
services/zerolag/migrations/versions/0009_tools.py   tool_events + model_tokens.tools
deploy/searxng/settings.yml                    SearXNG config (json format on, limiter off for internal use)
docker-compose.yml                             searxng service
```

---

### Task 1: Registry, calculator and clock

**Files:**
- Create: `tools/__init__.py`, `tools/registry.py`, `tools/calc.py`, `tools/clock.py`
- Test: `tests/test_tools_registry.py`, `tests/test_tools_calc.py`, `tests/test_tools_clock.py`

**Interfaces:**
- `ToolDef` (frozen dataclass):
  - `name: str`
  - `description: str` (shown to models)
  - `input_schema: dict` (strict JSON Schema, `additionalProperties: false`)
  - `timeout_s: float = 20`
  - `run: Callable[[dict, ToolContext], Awaitable[ToolResult]]`
- `ToolResult`:
  - `ok: bool`
  - `result: dict | None`
  - `error: str | None`
  - `provider: str | None`
  - `cost_usd: Decimal`
- `ToolContext` carries `http` (an httpx client factory), `settings`, `resolver` (DNS, injectable) and `now()`.
- `REGISTRY: dict[str, ToolDef]` holds all five tools. `web_search`, `read_page` and `fetch_json` register stubs here that Tasks 2–3 fill in.
- `validate_input(tool: ToolDef, data: dict) -> dict` raises `ToolInputError(message)` with a plain sentence.
- `calc.evaluate(expr: str) -> float | int`:
  - an AST walker over `+ - * / // % **`, unary ±, parentheses, int/float literals and the names `pi` and `e`;
  - functions `sqrt abs round min max floor ceil`;
  - exponent ≤ 1000, intermediate magnitude ≤ 1e308, expression ≤ 200 characters, AST nodes ≤ 200;
  - a violation → `CalcError` with "That calculation isn't supported." or "That number is too large.".
- `clock.datetime_now(input) -> dict` uses `zoneinfo`; an unknown zone → plain error.
- [ ] **Step 1: Write the failing tests.**
  - Registry has exactly the five names with schemas.
  - Schema rejects extra keys.
  - Calculator:
    - `2+3*4` → 14
    - `(1.1+2.2)*3` ≈ 9.9
    - `sqrt(16)` → 4
    - `9**9**9` → too large, in < 100 ms
    - `__import__('os')` → unsupported
    - `().__class__` → unsupported
    - a 201-character expression → unsupported
  - Clock:
    - `datetime_now()` → ISO now in UTC
    - with `timezone "Asia/Kolkata"`
    - convert `2026-11-28T10:00` from `Asia/Kolkata` to `America/New_York`
    - a bad zone → plain error
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(tools): tool registry, calculator and clock`.

### Task 2: Safe public fetch, read_page and fetch_json

**Files:**
- Create: `tools/public_fetch.py`, `tools/web.py`
- Modify: `services/zerolag/pyproject.toml` (`trafilatura` via uv)
- Test: `tests/test_tools_public_fetch.py`, `tests/test_tools_web.py`

**Interfaces:**
- `async def public_get(url: str, *, resolver, client_factory, max_bytes: int, timeout_s: float, max_redirects: int = 3, accept: tuple[str, ...]) -> FetchResult`.
  - `FetchResult` has `final_url`, `status`, `content_type`, `body: bytes` and `truncated: bool`.
  - On refusal it raises `NotPublic(sentence)`; on failure, `FetchFailed(sentence)`.
  - **Algorithm:**
    1. parse the URL;
    2. check scheme, port and hostname rules;
    3. resolve all A/AAAA records with `resolver(host)`; refuse if any is non-public;
    4. connect to the first address via an httpx transport bound to that IP, with SNI and the Host header set to the hostname;
    5. stream the body until `max_bytes` and set `truncated`;
    6. follow up to 3 redirects manually, re-running steps 1–5 for each `Location`.
  - **Dependencies:** stdlib + httpx only, no zerolag imports, so Plan 2 can copy it into packages.
- `read_page(input, ctx)`:
  - accepts `text/html` or `text/plain`, with a 5 MB fetch;
  - extracts text with trafilatura (title included), falling back to a simple tag strip;
  - caps text at 100 KB, with `truncated` when cut.
- `fetch_json(input, ctx)`:
  - accepts `application/json` or `+json` only, with a 256 KB cap;
  - encodes `query` params safely;
  - non-JSON → "That address didn't return JSON.";
  - invalid JSON → "The reply wasn't valid JSON.".
- [ ] **Step 1: Write the failing tests** (fake resolver + httpx MockTransport; no network). Review Focus 1–3 are mandatory:
  - Public HTML → text and title.
  - Every private range refused: 10/8, 172.16/12, 192.168/16, 127/8, 169.254/16, 100.64/10, ::1, fc00::/7, fe80::/10, ::ffff:127.0.0.1, 0.0.0.0.
  - `localhost`, `api` (no dot), `x.internal` and port 8080 are refused.
  - A redirect to a private address is refused.
  - DNS rebinding: the resolver returns public then private; the connect goes to the checked IP.
  - An endless body is stopped at the cap with `truncated`.
  - A slow trickle times out at `timeout_s` (patch it small).
  - A 4-hop redirect chain → too many redirects.
  - `fetch_json`: JSON ok; HTML refused; invalid JSON; over 256 KB.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(tools): safe public fetch, read_page and fetch_json`.

### Task 3: Search providers and SearXNG service

**Files:**
- Create: `tools/search.py`, `deploy/searxng/settings.yml`
- Modify: `docker-compose.yml` (a `searxng` service: image `searxng/searxng` pinned by tag, internal default network only, no host port, settings mounted read-only, healthcheck), `config.py` (`searxng_url`, `tavily_api_key` (SecretStr), `tavily_cost_usd`), `.env.example` (`TAVILY_API_KEY=` commented, with a note)
- Test: `tests/test_tools_search.py`

**Interfaces:**
- `class SearchProvider(Protocol): name: str; async def search(query, n, ctx) -> list[dict]`.
- `SearxngProvider`: `GET {searxng_url}/search?q=&format=json&safesearch=1` with a 10 s timeout → top `n` results `{title, url, snippet=content}`.
- `TavilyProvider`: the Tavily search API with the key in the header or body as Tavily currently documents (verify), `max_results=n` → results.
- `async def search_with_fallback(query, n, ctx) -> ToolResult`:
  - SearXNG first;
  - on error, timeout or 0 results, and only if a Tavily key is set, Tavily;
  - `provider` set to the one that answered;
  - `cost_usd` is the Tavily cost only when Tavily answered;
  - neither available → `ok: false` "Web search isn't available right now.".
- The SearXNG URL is internal (`http://searxng:8080`) and is called directly, not through `public_get`.
- `settings.yml`:
  - `search.formats: [html, json]`, `server.limiter: false` (internal only), `server.secret_key` from env `SEARXNG_SECRET`;
  - a handful of general engines (duckduckgo, brave, bing, wikipedia, startpage — check names valid for the pinned version);
  - `outgoing.request_timeout: 6`.
- [ ] **Step 1: Write the failing tests** (MockTransport):
  - SearXNG ok → provider searxng, cost 0.
  - SearXNG 500 plus a Tavily key → provider tavily, cost from settings.
  - SearXNG 0 results plus a key → tavily.
  - SearXNG down and no key → `ok: false` with the exact sentence.
  - The Tavily key never appears in the result or logs (caplog).
  - `num_results` is honoured.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Add the service to compose. `docker compose -p zerolag up -d searxng` must become healthy, and `docker compose -p zerolag exec -T api python -c "import httpx;print(httpx.get('http://searxng:8080/search',params={'q':'zerolag','format':'json'}).status_code)"` must print 200. This makes a real search request; that's fine, it's free.
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(tools): SearXNG search with Tavily fallback`.

### Task 4: Tool gateway route, limits and metering

**Files:**
- Create: `tools/models.py`, `tools/routes.py`, `migrations/versions/0009_tools.py`
- Modify: `proxy/tokens.py` (`tools` column), `proxy/limits.py` (`spent_today` sums both tables; `tool_calls_last_minute`), `app.py` (router, an httpx client for tools), `usage/summary.py` (a "Tools" source and a `byTool` list)
- Test: `tests/test_tools_gateway.py`, extend `tests/test_usage_summary.py`, `tests/test_route_sweep.py`

**Interfaces:**
- **`ToolEvent`:**
  - `id` (`tev_`), `owner_id`, `agent_id` (nullable), `token_id`
  - `tool`, `provider` (nullable), `run_id` (nullable), `status` (`ok`|`error`|`refused`)
  - `cost_usd` Numeric(12,6), `latency_ms`, `created_at`
  - indexes `(owner_id, created_at)` and `(token_id, run_id)`
- **`POST /tools/{name}`:**
  - authenticated with `Authorization: Bearer zlm_…`, the same as the model gateway, via `proxy.tokens.authenticate`; builder/preview token age limits apply as today;
  - the body is the tool input.
  - **Check order:**
    1. token → 401
    2. tool exists → 404 "There's no tool called <name>."
    3. allowed for this token → 403 "This agent isn't set up to use <name>."
    4. input → 422 with the sentence
    5. per-run count ≥ 10 → 429 "This run has used its 10 tool calls."
    6. agent tool calls in the last minute ≥ 120 → 429 "This agent is making too many tool calls — slow down."
    7. daily cap → 429 with the cap sentence
  - Then the tool runs with `timeout_s` (timeout → `ok: false` "The tool took too long.").
  - A `ToolEvent` is recorded and **committed before the response**: refusals at steps 5–7 are recorded as `refused` with cost 0.
  - The response follows the gateway response shape.
- **Usage:** `/api/usage` gains source `tools` with cost and calls, plus `byTool: [{tool, calls, costUsd}]`; `byAgent` includes tool spend.
- [ ] **Step 1: Write the failing tests** (Review Focus 4 mandatory):
  - Each check-order case with its exact status and sentence.
  - Dev token calls all tools.
  - A preview token with `tools=["calculator"]` → calculator ok, web_search 403; null list → 403.
  - The 11th call in the same run → 429.
  - Without a run id each call is its own run, but the 121st call in a minute → 429.
  - Cap reached by model spend alone → tool 429.
  - Tool spend counts toward the cap (a Tavily-cost event pushes over).
  - The event is committed before the response (follow-up read sees it).
  - Keys absent from the response.
  - Usage includes the tools source and byTool.
  - Isolation: another owner's token can't affect counts.
  - Route sweep: unauthenticated → 401.
  - Drift test for migration 0009.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.**
- [ ] **Step 5: Commit** `feat(tools): tool gateway with limits and metering`.

### Task 5: Live check, docs

**Files:**
- Modify: `tests/test_live.py` (`test_live_tools`: dev token → `web_search` returns ≥ 1 result from searxng, `read_page` on `https://example.com` returns text, `fetch_json` on a stable public JSON endpoint returns JSON; `@pytest.mark.live`, driven over HTTP against the Docker stack at http://localhost:8000), README (the tools section, SearXNG and Tavily setup, limits, the safety rules, costs with the Tavily pricing source)

- [ ] **Step 1: Write the live test.** Don't run it; the controller runs it.
- [ ] **Step 2: Rebuild and start the stack** with `docker compose -p zerolag up -d --build api searxng`, then curl `/tools/calculator` with a throwaway dev token → `{ok: true, result: {result: 14}}` for `2+3*4`.
- [ ] **Step 3: Update the README.**
- [ ] **Step 4: Run all suites plus the fresh-clone gate.**
- [ ] **Step 5: Commit** `chore: SearXNG in the stack; tools docs; live tools test`.

## Done when

All suites, the fresh-clone gate and the live tools test pass. With a dev token, `curl localhost:8000/tools/web_search` returns real results from SearXNG; it falls back to Tavily when SearXNG is stopped and a key is set.
