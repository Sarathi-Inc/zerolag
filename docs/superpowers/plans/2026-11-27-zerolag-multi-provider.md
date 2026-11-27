# zerolag — Multi-provider models through the gateway: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Agents keep calling zerolag's gateway in Anthropic Messages format, and can now run on OpenAI models (and, once enabled, Kimi, Qwen, DeepSeek, Groq or OpenRouter). The gateway converts requests and replies, streamed or not, including tool calls, and meters and caps every call as it does for Claude.

**Architecture:** `config/models.yaml` gains a `providers:` section. A routing module turns (model, available keys) into a route: the provider's own key first, then OpenRouter, with Anthropic and OpenAI direct-only. The gateway runs its existing checks, resolves the route, and either forwards to Anthropic unchanged or runs the in-house converter (`zerolag/proxy/openai_compat/`): Anthropic request → OpenAI chat-completions request → provider → OpenAI reply or SSE → Anthropic reply or SSE. Metering reads the **converted** Anthropic-format output, so Plan 1's usage accounting, disconnect handling and exactly-once recording are reused unchanged.

**Tech Stack:** existing: Python 3.12, FastAPI, httpx, SQLAlchemy + Alembic, pytest. No new runtime dependencies. `python-dotenv` is already present through pydantic-settings.

**Spec:** `docs/superpowers/specs/2026-11-27-zerolag-multi-provider-design.md` (read all of it). Plan 1's guarantees are in `docs/superpowers/specs/2026-11-27-zerolag-level1-design.md` §5.11.

## Global Constraints

- Follow imo's *design*. Copy no code from `~/Workspace/something/imo`.
- No new runtime dependencies (no LiteLLM, no `openai` SDK).
- Model ids are `<provider>/<name>`. Bare names are accepted for Anthropic only (`claude-haiku-5-5`). Usage events always store the catalog id.
- Enabled models: `anthropic/claude-haiku-5-5`, `anthropic/claude-sonnet-5-5`, `openai/gpt-6-luna`, `openai/gpt-6.1-terra`, `openai/gpt-6.2-sol`. Every `large`-tier model is `enabled: false` (Opus, `gpt-6.2-astra`, `kimi-k3`). Every Moonshot, Qwen and Groq model is `enabled: false`.
- OpenAI prices (USD per 1M tokens, Standard tier, developers.openai.com/api/docs/pricing, read 2026-11-27). Columns: input / cached input / output; in brackets, input over 272K tokens (input / cached / output):
  - `gpt-6-luna`: 0.10 / 0.01 / 0.50 [0.20 / 0.02 / 0.75]
  - `gpt-6.1-terra`: 1.00 / 0.05 / 5.00 [2.00 / 0.10 / 7.50]
  - `gpt-6.2-sol`: 2.00 / 0.10 / 10.00 [4.00 / 0.20 / 15.00]
  - `gpt-6.2-astra`: 8.00 / 0.40 / 40.00 [16.00 / 0.80 / 60.00]
  - All four: context 1,000,000, `max_output` 32,000, tools true, vision true.
- OpenRouter-routed calls cost catalog price × `fee_multiplier` (default `1.06`).
- Plan 1 guarantees hold on every new path: the check order, releasing the request transaction before the upstream call, recording usage in a fresh session before responding, recording exactly once (including disconnects), and never returning a caller's or provider's key or any upstream header other than `content-type` and `request-id`.
- No billed call is recorded at $0. When a provider reports no usage, record an **estimate** with `estimated = true`.
- Untranslatable Anthropic features are refused with 400 `invalid_request_error` `'<feature>' is not supported for model '<id>'`. `cache_control` and `metadata` are the only fields dropped silently.
- No real provider calls in the default suite. One live OpenAI test, run only with the user's OK.

## Review Focus

1. **Parallel tool calls in one streamed reply:** fragments for `index` 0 and 1 interleave, and the first fragment of index 1 has no `id`. That gives two separate `tool_use` blocks with the right inputs, and a stable generated id for the second. Test: Task 5.
2. **Usage arriving after `finish_reason`:** OpenAI sends usage in a final chunk with `choices: []`. The `message_delta` with stop reason and usage is still emitted once, and metering sees it. Test: Task 5.
3. **Tool-only replies:** `content: null` (or `""`) with tool calls produces only `tool_use` blocks, with no empty text block. Test: Tasks 4 and 5.
4. **Mixed user turns:** one user message with two `tool_result` blocks followed by text becomes two `tool` messages, in order, then one `user` text message. Test: Task 3.
5. **A malformed provider reply:** a 200 with a non-JSON body, or an SSE line that isn't JSON, never crashes the gateway. The call is recorded (estimated if no usage was seen) and the caller gets a well-formed error or a stream that ends cleanly. Test: Task 7.

---

## File structure

```
config/models.yaml                                  + providers:, OpenAI models, disabled others
services/zerolag/zerolag/models_catalog/catalog.py  ProviderInfo, schema changes, Catalog.providers
services/zerolag/zerolag/models_catalog/routing.py  NEW: load_provider_keys, Route, effective_route, resolve_model_name, configured_providers
services/zerolag/zerolag/models_catalog/routes.py   NEW: GET /api/models
services/zerolag/zerolag/proxy/metering.py          cost_usd (long-context cache read, fee multiplier), estimated column, estimate_usage
services/zerolag/migrations/versions/0004_usage_estimated.py  NEW
services/zerolag/zerolag/proxy/openai_compat/__init__.py      NEW
services/zerolag/zerolag/proxy/openai_compat/request.py       NEW: Anthropic → OpenAI request
services/zerolag/zerolag/proxy/openai_compat/response.py      NEW: non-stream reply, usage, errors
services/zerolag/zerolag/proxy/openai_compat/stream.py        NEW: OpenAI SSE → Anthropic SSE
services/zerolag/zerolag/proxy/upstream.py          route-aware Anthropic forward + OpenAI forward/stream
services/zerolag/zerolag/proxy/routes.py            routing in run_checks; OpenAI branch; Plan 1 parked fixes
services/zerolag/zerolag/app.py                     provider_keys, models router
services/zerolag/tests/…                            one test module per task (named below)
README.md                                           using other models
```

---

### Task 1: Providers and the multi-provider catalog

**Files:**
- Modify: `services/zerolag/zerolag/models_catalog/catalog.py`, `services/zerolag/zerolag/models_catalog/__init__.py`, `config/models.yaml`, `services/zerolag/zerolag/proxy/metering.py` (`cost_usd` only)
- Test: `services/zerolag/tests/test_catalog.py` (extend), `services/zerolag/tests/test_metering.py` (extend)

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) ProviderInfo(name: str, label: str, env_key: str, base_url: str, wire: Literal["anthropic","openai"], openrouter_fallback: bool, base_url_env: str | None = None, fee_multiplier: Decimal = Decimal("1"))`. Property `effective_base_url` returns `os.environ[base_url_env]` when that is set, else `base_url`.
  - `LongContextPrice` gains `cache_read_per_mtok: Decimal | None = None`. In YAML, `long_context` accepts `threshold_tokens`, `input_per_mtok`, `output_per_mtok` and optionally `cache_read_per_mtok`.
  - `ModelInfo` gains `openrouter_model: str | None = None`.
  - Validation changes:
    - `id` must start with `f"{provider}/"`, and `provider` must be a key of `providers:`. `api_model` may contain `/`.
    - `providers:` is required. Each provider entry is validated, and unknown keys are rejected.
    - `wire` must be `anthropic` or `openai`, and `fee_multiplier` must be ≥ 1.
  - `Catalog.providers -> dict[str, ProviderInfo]`, `Catalog.provider(name) -> ProviderInfo | None`.
  - `cost_usd`: above the long-context threshold, cache reads use `long_context.cache_read_per_mtok` when it is set. New keyword argument `fee_multiplier: Decimal = Decimal("1")` multiplies the total before rounding.
- `models.yaml`:
  - Providers exactly as spec §5.1:
    - `anthropic`: `base_url_env: ZEROLAG_ANTHROPIC_BASE_URL`, `openrouter_fallback: false`.
    - `openai`: `openrouter_fallback: false`.
    - `qwen`: `base_url_env: QWEN_BASE_URL`.
    - `openrouter`: `fee_multiplier: 1.06`, `openrouter_fallback: false`.
  - Models: the 3 Claude entries unchanged (no `openrouter_model`: Anthropic is direct-only).
  - The 4 OpenAI models from Global Constraints.
  - Disabled, with imo prices, `# verify` and `openrouter_model` aliases:
    - `moonshot/kimi-k2.7-code` (small; 0.73/3.50, cache read 0.73, context 262144, max_output 64000, vision true, `moonshotai/kimi-k2.7-code`)
    - `moonshot/kimi-k3` (large; 3.0/15.0, cache read 3.0, context 1048576, max_output 64000, vision true, `moonshotai/kimi-k3`)
    - `qwen/qwen3.7-flash` (small; 0.03/0.13, cache read 0.03, context 1000000, max_output 32000, vision true, `qwen/qwen3.7-flash`)
    - `qwen/qwen3-coder-next` (small; 0.12/0.80, cache read 0.12, context 262144, max_output 32000, `qwen/qwen3-coder-next`)
    - `qwen/qwen3.7-max` (standard; 1.48/4.42, cache read 1.48, context 1000000, max_output 32000, `qwen/qwen3.7-max`)
    - `groq/llama-3.1-8b-instant` (small; api_model `llama-3.1-8b-instant`, 0.05/0.08, cache read 0.05, context 131072, max_output 8192, `meta-llama/llama-3.1-8b-instruct`)
    - `groq/gpt-oss-20b` (small; api_model `openai/gpt-oss-20b`, 0.075/0.30, cache read 0.075, context 131072, max_output 65536, `openai/gpt-oss-20b`)
    - `groq/gpt-oss-120b` (small; api_model `openai/gpt-oss-120b`, 0.15/0.60, cache read 0.15, context 131072, max_output 65536, `openai/gpt-oss-120b`)
  - Header comment: tiers, Opus and every large model restricted, OpenAI prices verified 2026-11-27, other providers' prices taken from imo 2026-08-19 and to verify, and prices drive estimates and limits only.

- [ ] **Step 1: Write failing tests.**
  - `test_repo_catalog_providers`: the repo catalog has providers `anthropic, openai, moonshot, qwen, deepseek, groq, openrouter`. `openai.wire == "openai"`, `anthropic.wire == "anthropic"`, `openrouter.fee_multiplier == Decimal("1.06")`, and `openai.openrouter_fallback is False`.
  - `test_repo_catalog_enabled_set`: `{m.id for m in catalog.models if m.enabled}` equals the 5 ids from Global Constraints exactly.
  - `test_openai_prices`: `gpt-6.2-sol` has input `2.00`, cache read `0.10`, output `10.00`, `long_context` threshold 272000 with input `4.00`, cache read `0.20`, output `15.00`.
  - `test_api_model_may_contain_slash`: `groq/gpt-oss-20b` has `api_model == "openai/gpt-oss-20b"`.
  - `test_catalog_rejects_unknown_provider` and `test_catalog_rejects_id_without_provider_prefix`: tmp YAML → `CatalogError` naming the entry.
  - `test_effective_base_url_env_override`: with `monkeypatch.setenv("QWEN_BASE_URL", "https://x")`, `provider("qwen").effective_base_url == "https://x"`.
  - `test_cost_long_context_cache_read` (metering): `gpt-6.2-sol`, `Usage(input_tokens=300000, cache_read_tokens=100000, output_tokens=1000)` → `(300000·4 + 100000·0.20 + 1000·15)/1e6 = 1.235000`.
  - `test_cost_fee_multiplier`: Sonnet, input 1,000,000 → `cost_usd(m, u, fee_multiplier=Decimal("1.06")) == Decimal("2.120000")`.
  - The existing catalog and metering tests still pass.
- [ ] **Step 2: Run them to see them fail.** `uv run --package zerolag pytest services/zerolag/tests/test_catalog.py services/zerolag/tests/test_metering.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(models): provider registry and multi-provider catalog`.

---

### Task 2: Provider keys, routing, and `GET /api/models`

**Files:**
- Create: `services/zerolag/zerolag/models_catalog/routing.py`, `services/zerolag/zerolag/models_catalog/routes.py`
- Modify: `services/zerolag/zerolag/app.py`, `services/zerolag/tests/conftest.py` (fixture passes `provider_keys`), `services/zerolag/tests/test_route_sweep.py` only if it needs to (`/api/models` has no path parameter, so the 401 sweep covers it automatically)
- Test: `services/zerolag/tests/test_routing.py`, `services/zerolag/tests/test_models_api.py`

**Interfaces:**
- Consumes: `Catalog`, `ProviderInfo` (Task 1). `Settings.anthropic_api_key`, `Settings.model_config["env_file"]`.
- Produces:
  - `load_provider_keys(catalog: Catalog, *, env_file: Path | None, environ: Mapping[str, str]) -> dict[str, str]`: for each provider `env_key`, `environ` takes precedence over the `.env` file (`dotenv_values`). Empty values are dropped. It returns `{provider_name: key}`.
  - `@dataclass(frozen=True) Route(provider: ProviderInfo, api_model: str, key: str)` with `__repr__` that hides `key`.
  - `effective_route(catalog: Catalog, model: ModelInfo, keys: Mapping[str, str]) -> Route | None`, with exactly the rules of spec §5.3.
  - `configured_providers(catalog, keys) -> set[str]`: providers that have a key. (`resolve_tier` callers pass this.)
  - `resolve_model_name(catalog: Catalog, name: str) -> ModelInfo | None`: an exact catalog id, or a bare name matched only against `anthropic/<name>`.
  - `create_app(settings=None, *, upstream=None, provider_keys: Mapping[str, str] | None = None)`. When `provider_keys` is None, call `load_provider_keys(catalog, env_file=settings.model_config["env_file"], environ=os.environ)`. **In every case**, a non-empty `settings.anthropic_api_key` sets `keys["anthropic"]`, so the Plan 1 tests keep working. The result is stored as `app.state.provider_keys`.
  - conftest `app` fixture: `create_app(settings, upstream=upstream_mock, provider_keys={"openai": "test-openai-key"})`, so tests never read the real `.env`.
  - `GET /api/models` (login required) returns the list from spec §5.6, in catalog order. Prices are 2-dp strings, or more places when needed: use `str(Decimal)`.

- [ ] **Step 1: Write failing tests.**
  - `test_route_direct`: OpenAI model with keys `{"openai": "k"}` → `Route(provider=openai, api_model="gpt-6-luna", key="k")`.
  - `test_route_openai_never_via_openrouter`: keys `{"openrouter": "r"}` for an OpenAI model → None. Same for an Anthropic model.
  - `test_route_openrouter_fallback`: `moonshot/kimi-k2.7-code` with keys `{"openrouter": "r"}` → provider openrouter, `api_model == "moonshotai/kimi-k2.7-code"`.
  - `test_route_none_without_keys`: no keys → None for every model.
  - `test_route_repr_hides_key`: `"k" not in repr(route)`.
  - `test_resolve_model_name`: `"claude-haiku-5-5"` → Haiku. `"anthropic/claude-haiku-5-5"` → Haiku. `"openai/gpt-6-luna"` → Luna. `"gpt-6-luna"` → None. `"nope"` → None.
  - `test_load_provider_keys_precedence`: a tmp `.env` with `OPENAI_API_KEY=file` and `GROQ_API_KEY=` (empty), plus environ `{"OPENAI_API_KEY": "env"}` → `{"openai": "env"}`.
  - `test_models_api_lists_availability` (`test_models_api.py`): logged-in GET returns all catalog models. With the fixture keys (anthropic test key, openai test key), `available` is true for exactly the 5 enabled ids, false for every Moonshot, Qwen and Groq model, and false for every large model. No response contains the substring `"key"`.
  - The route sweep still passes, and it requires login for `/api/models`.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(models): provider keys, routing rules, and the models API`.

---

### Task 3: Converter — Anthropic request → OpenAI request

**Files:**
- Create: `services/zerolag/zerolag/proxy/openai_compat/__init__.py`, `services/zerolag/zerolag/proxy/openai_compat/request.py`
- Test: `services/zerolag/tests/test_openai_request.py`

**Interfaces:**
- Consumes: `ModelInfo`, `Route` (Tasks 1–2).
- Produces:
  - `class UnsupportedFeature(Exception)` with `.feature: str`, and `class BadRequest(Exception)` with `.message: str`.
  - `to_openai_request(body: dict, model: ModelInfo, route: Route, *, include_usage: bool = True, reasoning_off: bool | None = None) -> dict`. A pure function that implements the spec §5.5 request table.
  - `reasoning_off=None` means "send `reasoning_effort: "none"` when `route.provider.name == "openai"` and tools are present". `True` or `False` forces it on or off (Task 7's retry uses `False`).
  - `model` in the output is `route.api_model`.
  - Raises `UnsupportedFeature` for these features, naming them exactly: `thinking`, `server tools`, `document`, `citations`, `container`, `mcp_servers`, `thinking blocks`. Any tool with a `type` key other than `"custom"` is a server tool.
  - Raises `BadRequest` for an image sent to a model with `supports_vision: false` (`images are not supported for model '<id>'`), and for `max_tokens > model.max_output` (`max_tokens exceeds this model's limit of <n>`).

- [ ] **Step 1: Write failing table-driven tests**, one test per row of the spec table, each asserting the exact output fragment. They include:
  - `test_system_string_and_blocks`.
  - `test_text_and_image_parts`: base64 → `data:<media_type>;base64,<data>`, and url → url.
  - `test_assistant_tool_use_to_tool_calls`: the arguments are a `json.dumps` of the input.
  - `test_tool_results_then_text` (Review Focus 4): `[tool_result A, tool_result B, text "go on"]` → `[{"role":"tool","tool_call_id":"A",...}, {"role":"tool","tool_call_id":"B",...}, {"role":"user","content":"go on"}]`, in that order. A `tool_result` whose content is a list of text blocks is joined with `\n`. With `is_error: true` the content is prefixed `"Error: "`.
  - `test_tools_and_tool_choice`: `auto`, `any` → `required`, `tool` → `{"type":"function","function":{"name":...}}`, `none`.
  - `test_max_tokens_field_by_provider`: OpenAI → `max_completion_tokens`, groq route → `max_tokens`.
  - `test_reasoning_off_for_openai_with_tools`: OpenAI with tools → `reasoning_effort == "none"`. Without tools → absent. With `reasoning_off=False` → absent.
  - `test_stream_options`: `stream: true` gives `stream_options == {"include_usage": True}`, and `include_usage=False` leaves it out.
  - `test_cache_control_and_metadata_dropped`.
  - `test_unsupported_features` (parametrized, one case per feature, including `{"type":"web_search_20260209",...}` → `server tools`).
  - `test_image_on_non_vision_model` and `test_max_tokens_over_limit`.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and ruff.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(proxy): convert Anthropic requests to OpenAI chat completions`.

---

### Task 4: Converter — non-streaming replies, usage, errors

**Files:**
- Create: `services/zerolag/zerolag/proxy/openai_compat/response.py`
- Test: `services/zerolag/tests/test_openai_response.py`

**Interfaces:**
- Consumes: `Usage` (metering).
- Produces:
  - `usage_from_openai(u: dict | None) -> Usage | None`. Returns None when `u` is falsy. `cached` is `prompt_tokens_details.cached_tokens`, or else `prompt_cache_hit_tokens`, or 0. `input_tokens = max(prompt_tokens − cached, 0)`.
  - `STOP_REASON: dict[str, str]` holds the mapping from spec §5.5.
  - `from_openai_response(data: dict, model_id: str) -> tuple[dict, Usage | None]`: returns the Anthropic `message` dict (`id: "msg_" + uuid4().hex`, `type: "message"`, `role: "assistant"`, `model: model_id`, `content`, `stop_reason`, `stop_sequence: None`, `usage` in Anthropic keys, or zeros when None) and the usage. A missing tool-call id becomes `"toolu_" + uuid4().hex`. If any tool call is present, `stop_reason` is `tool_use`.
  - `error_from_openai(status: int, body: bytes) -> tuple[int, str, str]`: returns (status to return, Anthropic error type, message).
    - 400 → (400, `invalid_request_error`, provider message)
    - 401/403 → (**502**, `api_error`, "The model provider rejected zerolag's credentials")
    - 404 → (404, `not_found_error`, provider message)
    - 429 → (429, `rate_limit_error`, provider message)
    - other 5xx → (status, `api_error`, provider message)
    - The provider message is `error.message` from the body, or "The model provider returned an error" when it isn't readable.
    - Plan decision: provider 401/403 becomes 502, not passed through as 401, because the official SDK turns 401 into an `AuthenticationError` that blames the caller's `zlm_` token.

- [ ] **Step 1: Write failing tests.**
  - `test_text_reply`, and `test_tool_only_reply_has_no_empty_text_block` (Review Focus 3: `content: None` and `""`).
  - `test_tool_calls_force_tool_use_stop`: `finish_reason "stop"` with tool calls → `tool_use`.
  - `test_unparseable_arguments_become_empty_input`.
  - `test_usage_cached_inclusive`: `{"prompt_tokens":100,"completion_tokens":7,"prompt_tokens_details":{"cached_tokens":40}}` → `Usage(input_tokens=60, output_tokens=7, cache_read_tokens=40)`. Also DeepSeek's `prompt_cache_hit_tokens: 30`. `None` → None.
  - `test_error_mapping` (parametrized over 400/401/403/404/429/500/529 and an unreadable body).
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and ruff.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(proxy): convert OpenAI replies, usage and errors to Anthropic format`.

---

### Task 5: Converter — streamed replies

**Files:**
- Create: `services/zerolag/zerolag/proxy/openai_compat/stream.py`, `services/zerolag/tests/fixtures/openai_stream_tool.sse` (recorded-shape fixture, hand-written)
- Test: `services/zerolag/tests/test_openai_stream.py`

**Interfaces:**
- Consumes: `usage_from_openai`, `STOP_REASON` (Task 4).
- Produces: `class StreamTranslator(model_id: str)`:
  - `feed(chunk: bytes) -> bytes`: consumes provider SSE bytes, which may split anywhere, and returns Anthropic SSE bytes (`event: <name>\ndata: <json>\n\n`) for every event completed by this chunk. It handles `data: [DONE]`, ignores non-JSON `data:` lines (Review Focus 5), and ignores comment lines.
  - `close() -> bytes`: emits whatever hasn't been sent yet, at most once: open blocks' `content_block_stop`, then `message_delta` (stop reason, Anthropic-keyed usage, or `{output_tokens: 0}` when none), then `message_stop`. If `message_start` was never sent, it emits that first.
  - `usage -> Usage | None`, `output_chars -> int` (text plus tool-argument characters emitted), `saw_usage -> bool`.
  - Event order: `message_start` (with `usage: {input_tokens: 0, output_tokens: 0}`) is sent on the first chunk. Text deltas go to a text block opened on first text. Each tool call `index` gets its own `tool_use` block: `content_block_start` with id, name and `input: {}`, then `input_json_delta` with `partial_json` fragments. A new block closes the previous open block. The `finish_reason` is remembered. `message_delta` and `message_stop` are sent once, from `close()` or on `[DONE]` (whichever comes first), so usage that arrives after `finish_reason` is included (Review Focus 2). Missing tool-call ids are generated, stable per index.

- [ ] **Step 1: Write failing tests.**
  - `test_text_stream_event_sequence`: a text-only stream gives the exact event-name sequence `message_start, content_block_start, content_block_delta×N, content_block_stop, message_delta, message_stop`. The `message_delta` has `stop_reason: "end_turn"` and `usage.output_tokens == 12` (from the final usage chunk with `choices: []`).
  - `test_parallel_tool_calls_interleaved` (Review Focus 1): fragments for index 0 and 1 interleave, and the first fragment of index 1 has no id → two `tool_use` blocks. Concatenating each block's `partial_json` gives `{"city":"Paris"}` and `{"city":"Rome"}`. The second id starts with `toolu_`. The stop reason is `tool_use`.
  - `test_split_at_every_byte`: feeding the fixture one byte at a time gives the same output as feeding it whole.
  - `test_garbage_line_ignored` (Review Focus 5) and `test_close_without_done_finishes_once` (close called twice → the second call returns `b""`).
  - `test_no_usage_stream`: `saw_usage is False`, `usage is None`, `output_chars` is the text length.
  - `test_sdk_reconstructs_tool_use`: feed the fixture through the translator, then parse the resulting bytes with Plan 1's `UsageAccumulator` (usage matches), and check that the events are valid Anthropic stream events (each `data` JSON has the `type` equal to its `event` name).
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and ruff.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(proxy): translate OpenAI streams into Anthropic stream events`.

---

### Task 6: Estimated usage

**Files:**
- Modify: `services/zerolag/zerolag/proxy/metering.py`
- Create: `services/zerolag/migrations/versions/0004_usage_estimated.py`
- Test: `services/zerolag/tests/test_metering.py` (extend), `services/zerolag/tests/test_migrations.py` (unchanged, must pass)

**Interfaces:**
- Produces:
  - `UsageEvent.estimated: bool`, not null, server default false.
  - `record(..., estimated: bool = False)`.
  - `estimate_usage(request_body: dict, output_chars: int) -> Usage`. Input chars are every text in `system` plus every string in each message's content: text blocks, tool_result text, and the `json.dumps` of tool_use inputs and tool definitions. Then `input_tokens = ceil(chars / 2) + 1000 × image_count` and `output_tokens = ceil(output_chars / 2)`.

- [ ] **Step 1: Write failing tests.**
  - `test_estimate_usage`: system `"abcd"` plus a user `"hello!"` (10 chars) and one image, `output_chars=5` → `Usage(input_tokens=1005, output_tokens=3)`.
  - `test_estimate_never_zero_for_nonempty`: output `"x"` → `output_tokens == 1`.
  - `test_record_estimated_flag`: `record(..., estimated=True)` persists `estimated is True`, and the default is False.
  - `test_migrations_match_models` passes with 0004.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite and ruff.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(metering): estimated usage when a provider reports none`.

---

### Task 7: Gateway — route every call, the OpenAI path, and the Plan 1 parked fixes

**Files:**
- Modify: `services/zerolag/zerolag/proxy/upstream.py`, `services/zerolag/zerolag/proxy/routes.py`
- Test: `services/zerolag/tests/test_proxy.py`, `services/zerolag/tests/test_proxy_stream.py` (existing tests keep passing), `services/zerolag/tests/test_proxy_openai.py` (new)

**Interfaces:**
- Consumes: everything from Tasks 1–6, `app.state.provider_keys`.
- Produces:
  - `run_checks` is changed in place, keeping its order:
    1. token
    2. body
    3. `resolve_model_name` (unknown → 400 "not available")
    4. `enabled` (→ 400 "restricted")
    5. `effective_route` (None → 503 `api_error` `zerolag has no key configured for provider '<provider>'` with `x-should-retry: false`; this replaces Plan 1's single key check, and the existing test is updated to the new message)
    6. for `wire == "openai"`, `to_openai_request` dry-run validation: `UnsupportedFeature` → 400 `'<feature>' is not supported for model '<id>'`, `BadRequest` → 400 with its message
    7. daily cap
    8. agent rate limit

    `Checked` gains `route: Route`.
  - Anthropic wire: `upstream.forward` and `open_stream` take `route` and use `route.key` and `route.provider.effective_base_url`. The body is the caller's bytes **with `model` rewritten to `route.api_model`** only when the caller sent a catalog id (`anthropic/...`). Bare names are forwarded byte-for-byte as today.
  - OpenAI wire: `upstream.forward_openai(client, route, payload: dict) -> httpx.Response` and `upstream.open_stream_openai(client, route, payload) -> httpx.Response`. Both POST `{effective_base_url}/chat/completions` with `Authorization: Bearer <route.key>`, `content-type: application/json`, and a 600s timeout. No caller header is forwarded. The provider's `x-request-id` comes back as `request-id`.
  - OpenAI non-stream: on 200 → `from_openai_response` → JSON response. If usage is None or the body isn't JSON, record `estimate_usage(...)` with `estimated=True`; a non-JSON 200 returns 502 `api_error` "The model provider returned an unreadable reply". Errors → `error_from_openai`. Every outcome is recorded once via `_record_fresh`, with `fee_multiplier` from the route's provider.
  - OpenAI stream: `_MeteredStream` over a generator that feeds provider bytes to `StreamTranslator`, yields the translated bytes, and also feeds them to a `UsageAccumulator`. `finish()` yields `translator.close()` only if the generator is still running. It records the accumulator's usage when `translator.saw_usage`, else `estimate_usage(parsed, translator.output_chars)` with `estimated=True`.
  - Retries happen before any byte reaches the caller, at most one each: a 400 whose body mentions `stream_options` → resend with `include_usage=False`. A 400 mentioning `reasoning_effort` → resend with `reasoning_off=False`.
  - `record` and `_record_fresh` gain `estimated` and pass `fee_multiplier` through to `cost_usd`. `record` reads it from a new keyword argument; default 1.
  - **Plan 1 parked fixes, both wires:**
    - (a) The non-stream "forward → record" section runs under `anyio.CancelScope(shield=True)` with `anyio.move_on_after(630)`, so a cancelled request can't skip recording.
    - (b) Around `aread()` of a non-200 stream body, catch `httpx.HTTPError`, not just `TransportError`.

- [ ] **Step 1: Write failing tests** in `test_proxy_openai.py` (mock upstream; the fixture keys include `openai`).
  - `test_openai_nonstream_roundtrip`: the official Anthropic SDK (httpx2 wiring, as in test_proxy.py) calls `messages.create(model="openai/gpt-6-luna", ...)` → gets text. The mock saw `POST /chat/completions`, `Authorization: Bearer test-openai-key`, `model == "gpt-6-luna"`, and no `x-api-key` or `zlm_` anywhere in its headers. One event with `model_id == "openai/gpt-6-luna"`, cost from Luna prices, and `estimated is False`.
  - `test_openai_stream_tool_call_via_sdk`: the mock streams the Task 5 fixture. `messages.stream(...).get_final_message()` has a `tool_use` block with `input == {"city": "Paris"}`. One event, `streamed is True`.
  - `test_openai_stream_disconnect_metered_once`: same harness as Plan 1's send-blocked disconnect test → exactly one event.
  - `test_openai_no_usage_records_estimate`: a stream without a usage chunk → one event with `estimated is True` and `output_tokens > 0`.
  - `test_openai_stream_options_retry`: the first response is 400 mentioning `stream_options`, the second succeeds → the caller gets the stream, the mock saw 2 requests and the second has no `stream_options`. One event, estimated (no usage).
  - `test_openai_unsupported_feature_400`: `thinking` → 400 `'thinking' is not supported for model 'openai/gpt-6-luna'`, no upstream call, no event.
  - `test_openai_provider_401_is_502`: the mock returns 401 → the caller gets 502 `api_error` "The model provider rejected zerolag's credentials". One event with status 502.
  - `test_unrouted_model_503`: app with `provider_keys={}` and no Anthropic key, `openai/gpt-6-luna` → 503 with `x-should-retry: false`, no upstream call. Replaces the Plan 1 R14 test's message.
  - `test_malformed_200_is_recorded` (Review Focus 5): a non-JSON 200 → 502 "unreadable reply", one estimated event.
  - `test_anthropic_catalog_id_rewritten`: `model: "anthropic/claude-haiku-5-5"` → the mock (Anthropic path) received `model == "claude-haiku-5-5"`.
  - `test_nonstream_cancel_still_records` (parked fix a): cancel the request task while the mock upstream is sleeping → one event appears within 2s.
  - `test_stream_error_body_decoding_error_recorded` (parked fix b): a non-200 stream body raising `httpx.DecodingError` → 502, one event.
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.** Keep `routes.py` readable. If the OpenAI branch makes it much longer, move OpenAI orchestration into `proxy/openai_compat/gateway.py` with `async def handle_openai(request, checked, started) -> Response`.
- [ ] **Step 4: Run the full suite and ruff.** Expected: all pass, including every Plan 1 proxy test.
- [ ] **Step 5: Commit** `feat(proxy): route calls to any provider; OpenAI-format conversion in the gateway`.

---

### Task 8: Live OpenAI test and README

**Files:**
- Modify: `services/zerolag/tests/test_live.py`, `README.md`

**Interfaces:**
- Consumes: the gateway (Task 7).

- [ ] **Step 1: Write `test_live_openai_roundtrip`** (`@pytest.mark.live`, skipped unless `ZEROLAG_LIVE=1`). It uses real provider keys from the repo `.env` only inside this test. It covers signup → token → the official Anthropic SDK through the gateway with `model="openai/gpt-6-luna"`, `max_tokens=16`, "Say ok" → text returned. One event with `output_tokens > 0`, `cost_usd > 0` and `estimated is False`. Then `messages.stream` with the same prompt → final text, and one more event. Do not run it; check that it is collected and skipped.
- [ ] **Step 2: README**: a "Using other models" section.
  - Model ids are `provider/name`; bare Claude names still work.
  - `GET /api/models` shows what is available.
  - Add `OPENAI_API_KEY`, or another provider's key, to `.env`, then `docker compose up -d --build`.
  - Moonshot, Qwen and Groq models ship disabled until their prices are verified.
  - Unsupported Claude-only features are refused.
  - Usage without provider counts is estimated and flagged.
  - The Python SDK example uses `model="openai/gpt-6-luna"`.
- [ ] **Step 3: Run the full suite, ruff, and `-m live` collect-only.** Expected: all pass, and the live tests are skipped.
- [ ] **Step 4: Commit** `docs: other models through zerolag; live OpenAI test`.

---

## Done when

- The full suite passes. The live OpenAI test has passed once, with the user's OK. ruff is clean.
- In the running Docker app, the Anthropic SDK pointed at zerolag answers with `openai/gpt-6-luna` (streamed and not), and `GET /api/models` shows the 5 enabled models as available.
- Every Plan 1 behaviour is unchanged for Claude, including bare names.
