# zerolag Level 1 — Plan 1: Foundation (accounts, model catalog, model proxy)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A running zerolag backend where people sign up and log in, get a model token, and call Claude through a metering proxy that enforces model rules and spend limits, with every user's data kept apart.

**Architecture:** One FastAPI service (`services/zerolag`, Python package `zerolag`) on Postgres, using async SQLAlchemy 2 and Alembic. Accounts use server-side cookie sessions. A model catalog (`config/models.yaml`) plus a fixed tier rule decide which models exist and which are allowed. The model proxy is an Anthropic-compatible `/v1/messages` endpoint. The official Anthropic SDK works against it with only `base_url` and `api_key` changed. It holds zerolag's real key, checks the caller's token, model and limits, forwards the request (streaming or not), and records the tokens used and the cost.

**Tech Stack:** Python ≥ 3.12, uv workspace, FastAPI, uvicorn, SQLAlchemy 2 (asyncio) + asyncpg, Alembic, pydantic v2 + pydantic-settings, argon2-cffi, httpx, PyYAML, pytest + pytest-asyncio, ruff. Postgres 17 via Docker Compose.

**Spec:** `docs/superpowers/specs/2026-11-27-zerolag-level1-design.md` (§3 Constraints, §5.10 Accounts and isolation, §5.11 Model proxy and spend limits, §5.12 Models). Read §5.10–5.12 before starting.

### Where this plan sits (Level 1 roadmap)

| Plan | Delivers | Design build-order step |
|---|---|---|
| **1. Foundation (this plan)** | accounts, isolation, model catalog + tier rule, metering proxy with limits | 1 |
| 2. Clarify → compact PRD → approve | template manifests (`chat`, `io`), project state machine and tool gate, builder loop (through the proxy), PRD schema and versions, web UI (login, chat, PRD page), builder evals | 3 (+ the manifest part of 2) |
| 3. Generate + checks | `chat`/`io` skeletons answering over REST, MCP and A2A, slots, `report_done` fix loop | 2 + 4 |
| 4. Test screen | preview container, playground, io tester, test cases, "try the other tier" | 5 |
| 5. Package + deploy | Docker host deploy, Caddy, agent API keys, per-agent model tokens, smoke test through all three surfaces, zip download, deployed-agent limit | 6 |
| 6. Run history + traces in zerolag | | 7 |

Each later plan is written when the one before it is merged, against the code as it is then.

## Global Constraints

- Open source and self-hostable dependencies only (OSI licences). No Redis, no Vault.
- Python ≥ 3.12. Package manager: uv. Lint: ruff (default rules plus `I`).
- Models: Claude only in Level 1. Model ids are `provider/model` (e.g. `anthropic/claude-haiku-5-5`). Code outside `zerolag/models_catalog/` and `zerolag/proxy/upstream.py` must not hard-code a model name or an Anthropic URL.
- **Opus is restricted:** the `large` tier is disabled. Every Opus model has `enabled: false`, and the proxy refuses them.
- Default spend limit: **$5.00 per user per UTC day**. Default agent limit: **60 requests per minute per agent token**.
- Prices (USD per million tokens, from the Anthropic table cached 2026-11-03): Haiku 5.5 in $0.10 / out $0.50 (prompts over 100K tokens: $0.50 / $2.50), Sonnet 5.5 in $2.00 / out $10.00 / cache read $0.10, Opus 5.5 in $4.00 / out $20.00 / cache read $0.20. Cache writes cost 1.25× input for the 5-minute TTL and 2× for the 1-hour TTL. Haiku 5.5 cache read is not in the table. Use $0.01 (0.1× input) and mark it `# verify` in the YAML.
- Prices drive estimates and limits only. Usage is always counted from the provider's own token counts.
- Every owner-owned row has `owner_id`, and is reached only through `OwnerScope` (Task 4).
- No real Anthropic calls in the default test run. The one live test runs only when `ZEROLAG_LIVE=1`.
- The default kubectl context on this machine is another project's production cluster. Nothing in this plan calls kubectl.
- The repo-root `.env` holds `ANTHROPIC_API_KEY`. Never print it or commit it. `.env.example` documents every variable.

## Review Focus

1. **Email case and whitespace:** `" Alice@Example.com "` signs up as `alice@example.com`. Logging in with any case works, and a second signup in another case gets 409. Test: Task 3.
2. **Client hangs up mid-stream:** the tokens seen so far are still recorded, so a user can't dodge the meter by disconnecting. Test: Task 8.
3. **Upstream failures:** an Anthropic 4xx/5xx (e.g. 529 overloaded) is passed back unchanged, with status and body, and recorded with its status. A connection failure becomes a 502 with an Anthropic-shaped error body, never an unhandled 500. Test: Task 7.
4. **Spend limit edges:** spending exactly the limit refuses the next call, spending just under allows it, and the next UTC day starts at zero. Test: Task 6 (`spent_today`), Task 7 (refusal).
5. **Revoked or malformed tokens and bodies:** a revoked token gets 401 on its next call. A non-JSON body, or a body without `model`, gets 400 Anthropic-shaped. Test: Task 7.

Known and accepted: every in-flight call passes the cap and RPM checks before any is recorded, so N parallel calls can overshoot the limit by up to N calls' cost, and RPM is not enforced within a parallel burst. Documented in the README, not fixed in Level 1; a per-owner reservation is planned later.

---

## File structure

```
pyproject.toml                         uv workspace root (members: services/*), ruff config
docker-compose.yml                     postgres:17 on 5432, volume zerolag-pg
deploy/postgres/init.sql               CREATE DATABASE zerolag_test;
.env.example                           every variable, no values for secrets
config/models.yaml                     model catalog
services/zerolag/pyproject.toml
services/zerolag/alembic.ini
services/zerolag/migrations/env.py
services/zerolag/migrations/versions/0001_accounts.py
services/zerolag/migrations/versions/0002_model_tokens.py
services/zerolag/migrations/versions/0003_usage_events.py
services/zerolag/zerolag/__init__.py
services/zerolag/zerolag/app.py        create_app()
services/zerolag/zerolag/config.py     Settings
services/zerolag/zerolag/db.py         Base, engine/session factory, get_session dependency
services/zerolag/zerolag/ids.py        new_id()
services/zerolag/zerolag/http.py       require_json dependency, Anthropic-shaped error helper
services/zerolag/zerolag/accounts/{models,passwords,service,deps,routes}.py
services/zerolag/zerolag/scoped.py     OwnerScope
services/zerolag/zerolag/models_catalog/{catalog,router}.py
services/zerolag/zerolag/proxy/{tokens,token_routes,metering,sse,limits,upstream,routes}.py
services/zerolag/zerolag/usage/routes.py
services/zerolag/tests/conftest.py
services/zerolag/tests/test_*.py       (one per task, named below)
README.md                              dev setup section (Task 9)
```

---

### Task 1: Repo skeleton, settings, health check, test database

**Files:**
- Create: `pyproject.toml`, `docker-compose.yml`, `deploy/postgres/init.sql`, `.env.example`, `services/zerolag/pyproject.toml`, `services/zerolag/zerolag/{__init__,app,config,db,ids}.py`, `services/zerolag/tests/conftest.py`
- Test: `services/zerolag/tests/test_health.py`, `services/zerolag/tests/test_config.py`

**Interfaces:**
- Produces:
  - `zerolag.config.Settings(BaseSettings)` with fields (env names in brackets): `database_url: str` [`ZEROLAG_DATABASE_URL`, default `postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag`], `anthropic_api_key: SecretStr` [`ANTHROPIC_API_KEY`, default empty], `anthropic_base_url: str` [`ZEROLAG_ANTHROPIC_BASE_URL`, default `https://api.anthropic.com`], `models_config: Path` [`ZEROLAG_MODELS_CONFIG`, default `<repo>/config/models.yaml`], `default_daily_cap_usd: Decimal = Decimal("5.00")`, `agent_rpm_limit: int = 60`, `session_days: int = 30`, `cookie_secure: bool = False`, `login_max_failures: int = 10`, `login_window_minutes: int = 15`. Reads the repo-root `.env`.
  - `zerolag.db.Base` (DeclarativeBase), `make_engine(url: str) -> AsyncEngine`, `make_sessionmaker(engine) -> async_sessionmaker[AsyncSession]`, FastAPI dependency `get_session(request) -> AsyncIterator[AsyncSession]` (reads the sessionmaker from `app.state.sessionmaker`, commits on success, rolls back on error).
  - `zerolag.ids.new_id(prefix: str) -> str`: `f"{prefix}_{uuid4().hex}"`.
  - `zerolag.app.create_app(settings: Settings | None = None, *, upstream: httpx.AsyncClient | None = None) -> FastAPI`: builds the engine eagerly (no lifespan dependency, so `httpx.ASGITransport` works in tests), and stores `settings`, `sessionmaker` and `upstream` on `app.state`.
  - Test fixtures in `conftest.py`: `settings` (test DB URL from `ZEROLAG_TEST_DATABASE_URL`, default `.../zerolag_test`), `app`, `client: httpx.AsyncClient` (ASGI transport, base_url `http://test`), and a session-scoped `drop_all` + `create_all` from `Base.metadata`, with a `TRUNCATE ... RESTART IDENTITY CASCADE` of every table before each test. Also `upstream_mock`, an `httpx.MockTransport`-backed client whose handler a test can set; it is passed as `upstream=`.

- [ ] **Step 1: Write the failing tests.** `test_health_ok`: `GET /health` → 200, `{"status": "ok"}`. `test_settings_defaults`: `Settings(_env_file=None)` has `default_daily_cap_usd == Decimal("5.00")`, `agent_rpm_limit == 60`, and `anthropic_base_url == "https://api.anthropic.com"`. `test_settings_reads_env`: with `monkeypatch.setenv("ZEROLAG_AGENT_RPM_LIMIT", "7")`, `Settings(_env_file=None).agent_rpm_limit == 7`.
- [ ] **Step 2: Start Postgres and run the tests to see them fail.** Run: `docker compose up -d postgres && uv run --package zerolag pytest services/zerolag/tests -q`. Expected: import errors / FAIL.
- [ ] **Step 3: Implement the files above.** `docker-compose.yml`: `postgres:17`, user/password/db `zerolag`, port `5432:5432`, `./deploy/postgres/init.sql` mounted into `/docker-entrypoint-initdb.d/`, plus a healthcheck. `.env.example` lists every Settings env var plus `ANTHROPIC_API_KEY=` and `ZEROLAG_TEST_DATABASE_URL=`. Configure pytest-asyncio with `asyncio_mode = "auto"` and a session-scoped loop.
- [ ] **Step 4: Run tests.** Same command. Expected: 3 passed. Also `uv run ruff check .`: no errors.
- [ ] **Step 5: Commit** `chore: zerolag service skeleton, settings, health, test db`.

---

### Task 2: Accounts schema and migrations that can't drift

**Files:**
- Create: `services/zerolag/zerolag/accounts/models.py`, `services/zerolag/alembic.ini`, `services/zerolag/migrations/env.py`, `services/zerolag/migrations/versions/0001_accounts.py`
- Test: `services/zerolag/tests/test_migrations.py`

**Interfaces:**
- Produces ORM models (all `id: str` primary keys from `new_id`, all timestamps `timestamptz` in UTC):
  - `User`: `id` (`usr_`), `email: str` (unique, stored lowercased and stripped), `password_hash: str`, `daily_cap_usd: Decimal | None` (`Numeric(12, 6)`, an override of the default), `created_at`.
  - `LoginSession`: `id` (`ses_`), `user_id` FK → users ON DELETE CASCADE, `token_hash: str` (unique, sha256 hex), `created_at`, `expires_at`.
  - `LoginAttempt`: `id` (`la_`), `email: str` (indexed), `succeeded: bool`, `created_at` (indexed).
- `migrations/env.py` reads the URL from `Settings().database_url`, or from `-x url=...` when given, and uses `Base.metadata` as `target_metadata` (it imports every models module).

- [ ] **Step 1: Write the failing test** `test_migrations_match_models`: create a fresh database `zerolag_migrate_test` (drop it if it exists) through an admin connection, run `alembic upgrade head` against it programmatically (`alembic.command.upgrade` with the URL), then run `alembic.autogenerate.compare_metadata(MigrationContext.configure(conn), Base.metadata)` and assert the diff is `[]`. It runs again unchanged in Tasks 4 and 6, so a model change without a migration fails the suite.
- [ ] **Step 2: Run it to see it fail.** `uv run --package zerolag pytest services/zerolag/tests/test_migrations.py -v`. Expected: FAIL (no alembic config / tables missing).
- [ ] **Step 3: Implement** the models, Alembic config and `0001_accounts.py`, written by hand or autogenerated and then reviewed, creating the three tables and their indexes.
- [ ] **Step 4: Run all tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(accounts): users, sessions and login attempts schema`.

---

### Task 3: Sign up, log in, log out, me

**Files:**
- Create: `services/zerolag/zerolag/accounts/{passwords,service,deps,routes}.py`, `services/zerolag/zerolag/http.py`
- Modify: `services/zerolag/zerolag/app.py` (include the auth router)
- Test: `services/zerolag/tests/test_auth.py`

**Interfaces:**
- Consumes: `User`, `LoginSession`, `LoginAttempt` (Task 2), `get_session` (Task 1).
- Produces:
  - `passwords.hash_password(plain: str) -> str` and `passwords.verify_password(hash: str, plain: str) -> bool` (argon2-cffi `PasswordHasher` defaults).
  - `service.normalize_email(raw: str) -> str` (strip + lowercase). `service.signup(db, email, password) -> User` raises `EmailTaken`. `service.login(db, settings, email, password) -> str`, which returns the plaintext session token (`secrets.token_urlsafe(32)`) and raises `BadCredentials` or `TooManyAttempts`. `service.logout(db, token) -> None`. `service.user_for_token(db, token) -> User | None` (expired → None).
  - `deps.current_user` (FastAPI dependency): reads cookie `zl_session` and returns `User`, or raises 401 `{"detail": "Not logged in"}`.
  - `http.require_json` (dependency): a state-changing request without `Content-Type: application/json` gets 415. This is the CSRF guard, together with `SameSite=Lax`.
  - Routes: `POST /api/auth/signup {email, password}` → 201 `{id, email}` and sets the cookie. `POST /api/auth/login {email, password}` → 200 `{id, email}` and sets the cookie. `POST /api/auth/logout` → 204, deletes the session and clears the cookie. `GET /api/auth/me` → 200 `{id, email, daily_cap_usd}` (the effective limit as a string, e.g. `"5.00"`). Cookie: `zl_session`, HttpOnly, `SameSite=Lax`, `Secure=settings.cookie_secure`, `Max-Age = session_days`.
  - Validation: email must contain exactly one `@` with a dot in the domain part (pydantic `EmailStr` is fine if you add `email-validator`). Password length is 10–128 characters, otherwise 422.

- [ ] **Step 1: Write failing tests.**
  - `test_signup_sets_session_and_me_works`: signup → 201. The cookie `zl_session` is set. `GET /api/auth/me` → `email == "alice@example.com"`, `daily_cap_usd == "5.00"`.
  - `test_email_is_normalized` (Review Focus 1): signup `" Alice@Example.com "` → stored `alice@example.com`. Login with `"ALICE@example.COM"` → 200. Signup `"alice@EXAMPLE.com"` → 409 `{"detail": "An account with this email already exists"}`.
  - `test_login_wrong_password_is_generic`: → 401 `{"detail": "Email or password is incorrect"}`, and an unknown email gives the same body.
  - `test_login_throttled_after_10_failures`: 10 wrong passwords within 15 minutes, then the right password → 429 `{"detail": "Too many attempts. Try again in a few minutes."}`.
  - `test_logout_invalidates_session`: after logout, `GET /api/auth/me` → 401.
  - `test_expired_session_rejected`: set `expires_at` in the past → `me` → 401.
  - `test_short_password_rejected`: 9 characters → 422.
  - `test_post_without_json_content_type_is_415`: signup sent as form data → 415.
- [ ] **Step 2: Run them to see them fail.** `uv run --package zerolag pytest services/zerolag/tests/test_auth.py -v`. Expected: FAIL (404s).
- [ ] **Step 3: Implement** the modules above. Store only `sha256(token)` in `LoginSession.token_hash`. Throttle check: count of `LoginAttempt` rows with `succeeded = false` for the email within `login_window_minutes` ≥ `login_max_failures` → `TooManyAttempts`, checked before verifying the password. Record every attempt.
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(accounts): signup, login, logout, me with cookie sessions`.

---

### Task 4: Owner scope, model tokens, and the isolation sweep

**Files:**
- Create: `services/zerolag/zerolag/scoped.py`, `services/zerolag/zerolag/proxy/tokens.py`, `services/zerolag/zerolag/proxy/token_routes.py`, `services/zerolag/migrations/versions/0002_model_tokens.py`
- Modify: `services/zerolag/zerolag/app.py`
- Test: `services/zerolag/tests/test_model_tokens.py`, `services/zerolag/tests/test_route_sweep.py`

**Interfaces:**
- Consumes: `current_user` (Task 3).
- Produces:
  - `scoped.OwnerScope(db: AsyncSession, owner_id: str)` with `async get(model: type[T], id: str) -> T` (raises `HTTPException(404)` when the row is missing **or** owned by someone else), `async list(model: type[T], *where, order_by=None, limit: int | None = None) -> list[T]`, and `add(obj: T) -> T` (sets `obj.owner_id`). FastAPI dependency `scoped.owner_scope -> OwnerScope` built from `current_user`. Every owner-owned model has an `owner_id` column; `OwnerScope` uses it.
  - ORM `ModelToken`: `id` (`mtk_`), `owner_id` FK → users CASCADE (indexed), `agent_id: str | None`, `purpose: Literal["builder","preview","agent","dev"]`, `name: str`, `token_hash: str` (unique sha256 hex), `prefix: str` (the first 12 characters of the plaintext, for display), `created_at`, `last_used_at: datetime | None`, `revoked_at: datetime | None`.
  - `tokens.issue_token(db, owner_id: str, purpose: str, name: str, agent_id: str | None = None) -> tuple[str, ModelToken]`: plaintext `"zlm_" + secrets.token_urlsafe(32)`.
  - `tokens.authenticate(db, plaintext: str) -> ModelToken | None`: None when unknown or revoked, and updates `last_used_at`.
  - Routes (all `current_user`): `GET /api/model-tokens` → list `{id, name, purpose, prefix, created_at, last_used_at, revoked_at}` (never the hash or plaintext). `POST /api/model-tokens {name}` → 201 `{id, name, prefix, token}` with purpose `dev` and the plaintext **only here**. `DELETE /api/model-tokens/{id}` → 204, sets `revoked_at`.

- [ ] **Step 1: Write failing tests.**
  - `test_create_list_revoke_token`: the plaintext starts with `zlm_` and is returned once. The list doesn't contain `token`. After delete, `revoked_at` is set and `authenticate(...)` returns None. User B's `GET /api/model-tokens` is an empty list.
  - `test_route_sweep_requires_login` (`test_route_sweep.py`): iterate `app.routes`. Every `APIRoute` whose path starts with `/api/`, except `POST /api/auth/signup` and `POST /api/auth/login`, returns 401 without a cookie (fill path params with `"x"` and send `{}` JSON bodies).
  - `test_route_sweep_isolation`: a dict `ISOLATION_CASES: dict[tuple[str, str], Callable]` maps `(method, path)` to a setup function that creates a resource as user A and returns its id. The test asserts **every** `/api/` route with a path parameter is a key (a new route without an isolation case fails the test). For each case it asserts user B gets 404 and that the resource is unchanged for A. The first case is `DELETE /api/model-tokens/{id}`.
  - `test_migrations_match_models` (Task 2) still passes with the new table.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement** the scope, the token module, the routes and migration `0002`.
- [ ] **Step 4: Run all tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat: owner-scoped data access, model tokens, route isolation sweep`.

---

### Task 5: Model catalog and the tier rule

**Files:**
- Create: `config/models.yaml`, `services/zerolag/zerolag/models_catalog/{__init__,catalog,router}.py`
- Test: `services/zerolag/tests/test_catalog.py`, `services/zerolag/tests/test_router.py`

**Interfaces:**
- Produces:
  - `Tier = Literal["small", "standard", "large"]`. `TIER_ORDER = ("small", "standard", "large")`.
  - `@dataclass(frozen=True) LongContextPrice(threshold_tokens: int, input_per_mtok: Decimal, output_per_mtok: Decimal)`.
  - `@dataclass(frozen=True) ModelInfo(id: str, provider: str, api_model: str, label: str, tier: Tier, enabled: bool, input_per_mtok: Decimal, output_per_mtok: Decimal, cache_read_per_mtok: Decimal, context: int, max_output: int, supports_tools: bool, supports_vision: bool, long_context: LongContextPrice | None = None)`.
  - `class Catalog`: `@classmethod load(path: Path) -> Catalog` (validates: unique ids, `id == f"{provider}/{api_model}"`, known tier, non-negative prices; a bad file raises `CatalogError` naming the entry). `get(id: str) -> ModelInfo | None`. `by_api_model(provider: str, api_model: str) -> ModelInfo | None`. `resolve_tier(tier: Tier, *, prefer_provider: str | None, configured_providers: set[str]) -> ModelInfo`.
  - `resolve_tier` rules (spec §5.12): `large` → raise `TierDisabled`. Otherwise use enabled models of that tier whose provider is in `configured_providers`, preferring `prefer_provider` and taking the first in file order. If there are none, try **one tier down** (standard → small). If there is still none, raise `NoModelForTier(tier)`. It never goes up a tier.
  - `router.Complexity` (dataclass, all `bool`, default False): `multi_step`, `long_or_nuanced_writing`, `strict_structured_output`, `long_input`, `high_stakes`, `user_facing`. `router.pick_tier(c: Complexity) -> Tier`: any of the first five → `"standard"`, else `"small"`. It never returns `"large"`.
  - `models.yaml` entries: `anthropic/claude-haiku-5-5` (small, enabled, prices from Global Constraints, `long_context {threshold_tokens: 100000, input_per_mtok: 0.50, output_per_mtok: 2.50}`, context 1000000, max_output 128000, tools and vision true), `anthropic/claude-sonnet-5-5` (standard, enabled, 2.00/10.00/0.10), `anthropic/claude-opus-5-5` (large, `enabled: false`, 4.00/20.00/0.20).

- [ ] **Step 1: Write failing tests.**
  - `test_repo_catalog_loads`: `Catalog.load(<repo>/config/models.yaml)`. Haiku is small and enabled, Sonnet is standard and enabled, Opus is large and **disabled**, and Sonnet's `input_per_mtok == Decimal("2.00")`.
  - `test_resolve_small_and_standard`: with `configured_providers={"anthropic"}` → `anthropic/claude-haiku-5-5` and `anthropic/claude-sonnet-5-5`.
  - `test_resolve_large_refused`: → `TierDisabled`.
  - `test_resolve_falls_down_never_up`: a catalog (tmp YAML) with only a small model → `standard` resolves to that small model. A catalog with only a standard model → `small` raises `NoModelForTier`.
  - `test_resolve_unconfigured_provider`: `configured_providers=set()` → `NoModelForTier`.
  - `test_catalog_rejects_bad_entry`: an `id` that doesn't match `provider/api_model` → `CatalogError` whose message contains the id.
  - `test_pick_tier`: all False → small. Each of the five facts alone → standard. `user_facing` alone → small.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.** Parse prices as `Decimal(str(value))`.
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(models): catalog, tier resolution, complexity tier rule`.

---

### Task 6: Metering: cost, SSE usage, usage events, spend today

**Files:**
- Create: `services/zerolag/zerolag/proxy/{metering,sse,limits}.py`, `services/zerolag/migrations/versions/0003_usage_events.py`
- Test: `services/zerolag/tests/test_metering.py`, `services/zerolag/tests/test_sse.py`, `services/zerolag/tests/test_limits.py`

**Interfaces:**
- Consumes: `ModelInfo` (Task 5), `ModelToken` (Task 4), `User` (Task 2).
- Produces:
  - `@dataclass Usage(input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0, cache_write_5m_tokens: int = 0, cache_write_1h_tokens: int = 0)`. `Usage.from_anthropic(usage: dict) -> Usage`: `cache_creation_input_tokens` is split by `usage["cache_creation"]["ephemeral_5m_input_tokens"/"ephemeral_1h_input_tokens"]` when present, otherwise counted as 5-minute. Missing fields count as 0.
  - `metering.cost_usd(model: ModelInfo, u: Usage) -> Decimal`: the prompt total is `input + cache_read + cache_write_5m + cache_write_1h`. If `model.long_context` is set and the prompt total is over its threshold, use the long-context input and output prices. Cost = (`input·in + write_5m·in·1.25 + write_1h·in·2 + cache_read·cache_read_price + output·out`) / 1,000,000, rounded to 6 decimal places (`ROUND_HALF_UP`).
  - ORM `UsageEvent`: `id` (`use_`), `owner_id` (indexed), `agent_id: str | None` (indexed), `token_id`, `model_id: str`, the five token counts, `cost_usd: Numeric(12,6)`, `status_code: int`, `latency_ms: int`, `streamed: bool`, `created_at` (indexed). Index on `(owner_id, created_at)`.
  - `metering.record(db, *, token: ModelToken, model: ModelInfo, usage: Usage, status_code: int, latency_ms: int, streamed: bool) -> UsageEvent`.
  - `sse.UsageAccumulator`: `feed(chunk: bytes) -> None` (handles events split across chunks, `\n\n` and `\r\n\r\n` separators, and ignores non-JSON `data:` lines). `usage -> Usage`: from `message_start.message.usage`, then each `message_delta.usage` overriding any field it carries. Output tokens are cumulative, so take the latest value. `error -> dict | None`: the payload of an `event: error`.
  - `limits.effective_cap(user: User, settings: Settings) -> Decimal`. `limits.spent_today(db, owner_id: str, now: datetime) -> Decimal`: the sum of `cost_usd` since 00:00 UTC of `now`'s day. `limits.requests_last_minute(db, agent_id: str, now: datetime) -> int`.

- [ ] **Step 1: Write failing tests.**
  - `test_cost_sonnet_basic`: Sonnet, input 1,000,000 + output 100,000 → `Decimal("3.000000")`.
  - `test_cost_cache_writes_and_reads`: Sonnet, write_5m 1,000,000 → `2.500000`. write_1h 1,000,000 → `4.000000`. cache_read 1,000,000 → `0.100000`.
  - `test_cost_haiku_long_context`: Haiku, input 150,000 + output 10,000 → `(150000·0.50 + 10000·2.50)/1e6 = 0.100000`. Input 50,000 + output 10,000 → `(50000·0.10 + 10000·0.50)/1e6 = 0.010000`.
  - `test_usage_from_anthropic_split_cache`: `{"input_tokens": 5, "cache_creation_input_tokens": 30, "cache_creation": {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 20}, "cache_read_input_tokens": 7, "output_tokens": 3}` → `Usage(5, 3, 7, 10, 20)`.
  - `test_sse_accumulates_across_chunk_boundaries`: a recorded stream (`message_start` with input 25 and output 1, two `content_block_delta`, `message_delta` with output 42, `message_stop`) split into 7-byte chunks → `Usage(input_tokens=25, output_tokens=42)`.
  - `test_sse_error_event`: a stream with `event: error` / `data: {"type":"error","error":{"type":"overloaded_error",...}}` → `.error["error"]["type"] == "overloaded_error"`.
  - `test_spent_today_utc_boundary` (Review Focus 4): events at 23:59 UTC yesterday ($1) and 00:01 today ($2) → `spent_today(now=today 12:00)` == `2.000000`.
  - `test_effective_cap`: the user override `Decimal("1.50")` wins over the default, and None → `5.00`.
  - `test_migrations_match_models` still passes.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement** the modules and migration `0003`.
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(proxy): cost calculation, SSE usage accounting, usage events, spend today`.

---

### Task 7: Model proxy, non-streaming

**Files:**
- Create: `services/zerolag/zerolag/proxy/upstream.py`, `services/zerolag/zerolag/proxy/routes.py`
- Modify: `services/zerolag/zerolag/app.py`, `services/zerolag/zerolag/http.py` (add `anthropic_error`)
- Test: `services/zerolag/tests/test_proxy.py`

**Interfaces:**
- Consumes: `authenticate` (Task 4), `Catalog` (Task 5), `Usage`, `cost_usd`, `record`, `effective_cap`, `spent_today`, `requests_last_minute` (Task 6).
- Produces:
  - `http.anthropic_error(status: int, type_: str, message: str) -> JSONResponse` with body `{"type": "error", "error": {"type": type_, "message": message}}`.
  - Route `POST /proxy/anthropic/v1/messages`. Clients set the SDK's `base_url` to `<zerolag>/proxy/anthropic` and `api_key` to a `zlm_` token. The order of checks is fixed:
    1. Token from `x-api-key` or `Authorization: Bearer`. Missing, unknown or revoked → 401 `authentication_error` `"Invalid zerolag model token"`.
    2. Body must be a JSON object with a string `model`, otherwise 400 `invalid_request_error`.
    3. `catalog.by_api_model("anthropic", body["model"])`. Unknown → 400 `"Model '<m>' is not available on zerolag"`. `enabled` false → 400 `"Model '<m>' is restricted on zerolag"`.
    4. `spent_today(owner) >= effective_cap(user)` → 429 `rate_limit_error` `"Daily spend limit of $<cap> reached. It resets at 00:00 UTC."` (cap with 2 decimals).
    5. Token has `agent_id` and `requests_last_minute(agent_id) >= settings.agent_rpm_limit` → 429 `rate_limit_error` `"Too many requests for this agent. Try again in a minute."`.
    6. `upstream.forward(...)`.
  - `upstream.forward(client: httpx.AsyncClient, settings, body: bytes, incoming_headers) -> httpx.Response` (non-stream): POST `{anthropic_base_url}/v1/messages` with `x-api-key` = the real key, `content-type: application/json`, passing through `anthropic-version` (default `2023-06-01`) and `anthropic-beta` only. It never forwards the caller's auth headers. Timeout 600s.
  - Response: the upstream status and body are returned unchanged, with the `request-id` header passed through. Usage comes from the response body's `usage` when present, otherwise all zero. Every forwarded call records a `UsageEvent` (also for upstream 4xx/5xx). `httpx.TransportError` → 502 `api_error` `"Could not reach the model provider"` and records a zero-usage event with status 502.

- [ ] **Step 1: Write failing tests** (all use `upstream_mock`, no network).
  - `test_proxy_forwards_and_meters`: the mock returns 200 with `usage: {input_tokens: 1000, output_tokens: 200}` for Sonnet. The response body is identical to the mock's. The mock saw `x-api-key == settings.anthropic_api_key` and **not** the `zlm_` token. One `UsageEvent` with `cost_usd == Decimal("0.004000")`. The user's `GET /api/usage/today` is checked in Task 9.
  - `test_proxy_works_with_official_sdk`: `anthropic.AsyncAnthropic(base_url="http://test/proxy/anthropic", api_key=token, http_client=<ASGI client>)` with the mock → `messages.create(model="claude-haiku-5-5", max_tokens=10, messages=[...])` returns a `Message`. (Add `anthropic` as a **dev** dependency only.)
  - `test_proxy_rejects_missing_and_revoked_token` (Review Focus 5): no header → 401. A revoked token → 401. The body type is `authentication_error`.
  - `test_proxy_rejects_bad_body` (Review Focus 5): `b"not json"` → 400. `{}` → 400. Both are `invalid_request_error`. No upstream call.
  - `test_proxy_rejects_unknown_and_opus`: `"gpt-4o"` → 400 "not available". `"claude-opus-5-5"` → 400 "restricted". The mock is never called.
  - `test_proxy_daily_cap_boundary` (Review Focus 4): seed events totalling `4.999999` → allowed. Seed to exactly `5.000000` → 429 with message `"Daily spend limit of $5.00 reached. It resets at 00:00 UTC."`.
  - `test_proxy_agent_rpm_limit`: a token with `agent_id`, `settings.agent_rpm_limit=2`: the 3rd call within a minute → 429. A token without `agent_id` isn't limited per minute.
  - `test_proxy_passes_upstream_error_through` (Review Focus 3): the mock returns 529 `{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}` → the client gets 529 with that body. A `UsageEvent` with `status_code == 529`.
  - `test_proxy_upstream_unreachable` (Review Focus 3): the mock raises `httpx.ConnectError` → 502 `api_error`. An event with status 502.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL (404).
- [ ] **Step 3: Implement** `upstream.py` and `routes.py`. The catalog is loaded once in `create_app` (`app.state.catalog`). The route reads the body once as bytes and forwards those exact bytes.
- [ ] **Step 4: Run tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(proxy): Anthropic-compatible metering proxy with model rules and spend limits`.

---

### Task 8: Model proxy, streaming

**Files:**
- Modify: `services/zerolag/zerolag/proxy/upstream.py`, `services/zerolag/zerolag/proxy/routes.py`
- Test: `services/zerolag/tests/test_proxy_stream.py`

**Interfaces:**
- Consumes: Task 7's route and checks, `UsageAccumulator` (Task 6).
- Produces: when the body has `"stream": true`, the route uses `upstream.open_stream(...)` (httpx `client.send(request, stream=True)`) and returns a `StreamingResponse` that yields the upstream bytes **unchanged**, with `content-type: text/event-stream` and the upstream status. Every chunk is fed to a `UsageAccumulator`. A `finally:` block closes the upstream response and records **one** `UsageEvent` (`streamed=True`) with the accumulated usage. That happens on normal end, on an upstream `event: error`, and when the client disconnects (generator closed / `asyncio.CancelledError`). Recording uses a fresh DB session, since the request session may already be closed. A non-200 upstream on a stream request gets its body passed through as in Task 7.

- [ ] **Step 1: Write failing tests.**
  - `test_stream_passthrough_and_meter`: the mock streams a recorded Sonnet SSE body (input 25, output 42). The client receives byte-identical content. One event with `input_tokens == 25`, `output_tokens == 42`, `streamed is True`.
  - `test_stream_with_official_sdk`: `AsyncAnthropic(...).messages.stream(...)` with `get_final_message()` works through the proxy, and `final.usage.output_tokens == 42`.
  - `test_stream_client_disconnect_still_metered` (Review Focus 2): the mock yields `message_start` (input 25), then one delta, then waits on an `asyncio.Event` that never fires. The client reads the first chunk and closes the response. Within 2s, one event exists with `input_tokens == 25`.
  - `test_stream_upstream_error_event_metered`: the stream ends with `event: error` (overloaded) after `message_start`. The client receives the error event. The event is recorded with `input_tokens == 25`.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run all tests.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(proxy): streaming pass-through with usage metering, including disconnects`.

---

### Task 9: Usage API, live smoke test, developer README

**Files:**
- Create: `services/zerolag/zerolag/usage/routes.py`, `services/zerolag/tests/test_usage_api.py`, `services/zerolag/tests/test_live.py`
- Modify: `services/zerolag/zerolag/app.py`, `README.md`

**Interfaces:**
- Consumes: `spent_today`, `effective_cap` (Task 6), `current_user` (Task 3).
- Produces: `GET /api/usage/today` → `{"spent_usd": "0.004000", "cap_usd": "5.00", "remaining_usd": "4.996000", "resets_at": "<next 00:00 UTC ISO-8601>"}`, using only the caller's own events.

- [ ] **Step 1: Write failing tests.**
  - `test_usage_today_reports_own_spend_only`: user A makes one metered proxy call ($0.004 via the mock) and user B makes none. A sees `spent_usd == "0.004000"`. B sees `"0.000000"`. `remaining_usd` is consistent, and `resets_at` ends in `T00:00:00Z`.
  - `test_live_haiku_roundtrip` (marked `@pytest.mark.live`, skipped unless `ZEROLAG_LIVE=1`): real upstream, signup → create a dev token → the official SDK through the proxy, `claude-haiku-5-5`, `max_tokens=16`, "Say ok". The response has text, and one `UsageEvent` with `output_tokens > 0` and `cost_usd > 0`.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL (404). The live test is skipped.
- [ ] **Step 3: Implement** the route and register the `live` marker. Add a README "Develop" section: `docker compose up -d postgres`, `uv sync`, `uv run --package zerolag alembic -c services/zerolag/alembic.ini upgrade head`, `uv run --package zerolag uvicorn zerolag.app:create_app --factory --reload`, running the tests, running the live test, and how to point the Anthropic SDK at the proxy (`base_url=http://localhost:8000/proxy/anthropic`, `api_key=<zlm_ token>`). Note the known limit overshoot from concurrent calls.
- [ ] **Step 4: Run the full suite and the live test once.** `uv run --package zerolag pytest services/zerolag/tests -q`: all pass. Then `ZEROLAG_LIVE=1 uv run --package zerolag pytest services/zerolag/tests -m live -v`: 1 passed. It costs well under $0.01; ask the user before running it.
- [ ] **Step 5: Commit** `feat(usage): today's spend endpoint; live smoke test; dev README`.

---

## Done when

- The full suite passes locally, `ruff check .` is clean, and the live smoke test has passed once.
- A person can sign up, log in, create a token, call Claude Haiku or Sonnet through the proxy with the official SDK (streaming or not), and see today's spend. Opus, unknown models, revoked tokens and users over the limit are refused with Anthropic-shaped errors.
- Every `/api/` route requires login, and every route with an id has a passing isolation case.
