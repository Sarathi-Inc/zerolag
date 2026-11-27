# zerolag — multi-provider models through the gateway

Date: 2026-11-27
Status: draft, awaiting approval
Builds on: `2026-11-27-zerolag-level1-design.md` §5.11–5.12 and Plan 1 (merged)

## 1. Intent

Agents built by zerolag should be able to run on models other than Claude, the
way Something (imo) supports OpenAI, Kimi, Qwen, DeepSeek, Groq and OpenRouter.
The user asked to follow imo's design for this (2026-11-27). We follow its
**design**, not its code: imo's code stays a reference only.

The calling side does not change. An agent, the builder, or a developer keeps
calling zerolag's gateway in **Anthropic Messages format** with a `zlm_` token,
using the official Anthropic SDK. For a non-Claude model, the gateway converts
the request to the provider's OpenAI-compatible format, and converts the reply
(streamed or not, including tool calls) back to Anthropic format. Agent code is
therefore identical whatever model it runs on (user's choice: approach A).

## 2. Goals, non-goals, anti-goals

**Goals**

1. A provider registry with Anthropic, OpenAI, Moonshot (Kimi), Qwen
   (DashScope), DeepSeek, Groq and OpenRouter: key env var, base URL and wire
   format (`anthropic` or `openai`) for each.
2. A multi-provider model catalog in `config/models.yaml`, seeded from imo's
   list, with zerolag tiers and prices.
3. Routing as imo does it: the provider's own key first; otherwise OpenRouter
   when the model has an OpenRouter alias and an OpenRouter key is set.
   **Anthropic and OpenAI are direct-only**, never via OpenRouter.
4. An Anthropic ↔ OpenAI converter inside the gateway: requests, non-streaming
   replies, streamed replies (SSE), tools and tool calls, images, stop reasons,
   usage, and errors.
5. Every non-Claude call metered and capped exactly like a Claude call: same
   usage events, same $5/day cap, same per-agent rate limit.
6. `GET /api/models`: the catalog with an `available` flag, so the UI (Plan 2)
   and the builder can show what can run right now.

**Non-goals**: credits, plans and per-plan model allowlists (user declined,
2026-11-27); silent fallback to a default model (user declined, so unknown or
unreachable models are still refused); OpenAI's Responses API; native SDKs
for each provider; per-request routing inside an agent; embeddings and other
non-chat APIs.

**Anti-goals**

- A billed call recorded at $0. This includes providers that don't report
  usage while streaming.
- A request quietly changed in meaning, for example a dropped tool or image.
  Features that can't be converted are refused with a clear 400.
- Anthropic or OpenAI traffic sent through a third party because a key is
  missing.
- Any real provider key reaching a caller, a log or an agent container.

## 3. Constraints

- Open source only. The converter is written in-house on `httpx`, already a
  dependency. No LiteLLM and no `openai` SDK (as imo decided: one vendor's SDK
  for five vendors buys coupling).
- The Plan 1 gateway guarantees all still hold: checks run in order, the
  transaction is released before the upstream call, usage is recorded before
  responding, and a disconnected stream is metered exactly once.
- **Frontier models stay disabled.** Opus, GPT-5.6 Sol and Kimi K3 are in the
  catalog with `enabled: false`, consistent with the Opus restriction.

## 4. Approaches (decided)

| | Approach | Verdict |
|---|---|---|
| **A** | Convert inside zerolag's gateway; agents always speak Anthropic format | **Chosen** (user, 2026-11-27) |
| B | A second, OpenAI-style gateway endpoint passing calls straight through | Rejected: agent code would differ per provider |
| C | LiteLLM does the conversion | Rejected: large dependency we don't control, and metering would have to trust its usage numbers |

## 5. Design

### 5.1 Providers (`config/models.yaml`, new `providers:` section)

| name | env key | base URL | wire | OpenRouter fallback |
|---|---|---|---|---|
| anthropic | `ANTHROPIC_API_KEY` | `https://api.anthropic.com` (`ZEROLAG_ANTHROPIC_BASE_URL` overrides) | anthropic | never |
| openai | `OPENAI_API_KEY` | `https://api.openai.com/v1` | openai | never |
| moonshot | `MOONSHOT_API_KEY` | `https://api.moonshot.ai/v1` | openai | yes |
| qwen | `DASHSCOPE_API_KEY` | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` (`QWEN_BASE_URL` overrides) | openai | yes |
| deepseek | `DEEPSEEK_API_KEY` | `https://api.deepseek.com/v1` | openai | yes |
| groq | `GROQ_API_KEY` | `https://api.groq.com/openai/v1` | openai | yes |
| openrouter | `OPENROUTER_API_KEY` | `https://openrouter.ai/api/v1` | openai | — (it is the gateway) |

Keys are read from the process environment and the repo `.env`. Docker
Compose already passes `.env` into the container. A provider is
**configured** when its key is non-empty.

### 5.2 Model catalog

- Model `id` is `<provider>/<name>` (e.g. `openai/gpt-5.6-luna`,
  `groq/gpt-oss-20b`). `api_model` is the string sent to the provider and may
  itself contain `/` (Groq's `openai/gpt-oss-20b`). The id-matches-api_model
  check is relaxed to "id starts with `<provider>/`".
- New optional field `openrouter_model`, the model's id on OpenRouter.
- imo tiers map to zerolag tiers: cheap → `small`, balanced → `standard`,
  frontier → `large` (disabled).
- **Which models are enabled** (user, 2026-11-27): Claude and **OpenAI**,
  with OpenAI prices verified. Every other provider's models ship
  `enabled: false`, with imo's prices marked "to verify", until each is checked.
- **OpenAI**: the current GPT-6 family, priced from OpenAI's pricing page
  (developers.openai.com/api/docs/pricing, read 2026-11-27, Standard tier, per
  1M tokens). All four ids were confirmed against the account's
  `GET /v1/models`:

  | id | tier | input | cached input | output | over 272K input (in / cached / out) |
  |---|---|---|---|---|---|
  | `openai/gpt-6-luna` | small | 0.10 | 0.01 | 0.50 | 0.20 / 0.02 / 0.75 |
  | `openai/gpt-6.1-terra` | standard | 1.00 | 0.05 | 5.00 | 2.00 / 0.10 / 7.50 |
  | `openai/gpt-6.2-sol` | standard | 2.00 | 0.10 | 10.00 | 4.00 / 0.20 / 15.00 |
  | `openai/gpt-6.2-astra` | large (**disabled**) | 8.00 | 0.40 | 40.00 | 16.00 / 0.80 / 60.00 |

  The pricing page lists no context size or output limit. The catalog uses
  context 1,000,000 and `max_output` 32,000 (conservative; verified by the
  live test). Pricing above 272K uses `long_context`, which gains an optional
  `cache_read_per_mtok`. Claude stays the default within each tier, and
  OpenAI models are used only when named.
- Other providers, from imo's 2026-08-19 list (disabled, prices to verify):
  - Moonshot: `kimi-k2.7-code` (small), `kimi-k3` (large, disabled).
  - Qwen: `qwen3.7-flash`, `qwen3-coder-next` (small), `qwen3.7-max`
    (standard).
  - Groq: `llama-3.1-8b-instant`, `gpt-oss-20b`, `gpt-oss-120b` (small).
  - DeepSeek: provider registered, no models seeded (imo had none).
- Prices for OpenAI-format models: input, output and cached-input (cache read)
  per million tokens. Where imo listed no cached price, use the input price.
  That over-charges, which is the safe direction.

### 5.3 Routing (`effective_route(model) → (provider, api_model) | None`)

1. The model's own provider is configured → that provider, `api_model`.
2. The provider is `anthropic` or `openai` → `None` (direct-only).
3. The model has `openrouter_model` and OpenRouter is configured →
   OpenRouter, `openrouter_model`.
4. Otherwise `None`. If the model is in the catalog and enabled but has no
   route, the gateway refuses with 503 `api_error` `zerolag has no key
   configured for provider '<provider>'` and `x-should-retry: false`, which
   extends Plan 1's R14. An unknown model is still 400 "not available".

`resolve_tier` and "configured providers" use the same rule, so a model
counts as available exactly when it is routable.

### 5.4 The model name a caller sends

- A catalog id (`openai/gpt-5.6-luna`) works for every model.
- A bare Anthropic name (`claude-haiku-5-5`) keeps working, so Plan 1 callers
  and the official SDK's own model names don't break.
- Bare names for other providers are refused: the provider must be explicit.
- The id's name part is zerolag's short name, not necessarily `api_model`
  (e.g. `groq/gpt-oss-20b` sends `api_model: openai/gpt-oss-20b`).
  `anthropic/claude-haiku-5-5` also works.
- Usage events always store the catalog id, as they already do.
- `max_tokens` above the model's `max_output` is refused with 400
  (`max_tokens exceeds this model's limit of <n>`), never quietly clamped.
- The gateway check order is unchanged. The "no provider key" check (Plan 1
  R14) becomes per routed provider.

### 5.5 The converter (`zerolag/proxy/openai_compat/`)

**Request (Anthropic → OpenAI chat completions)**

| Anthropic | OpenAI |
|---|---|
| `system` (string or text blocks) | first message `{"role":"system"}` |
| user/assistant text blocks | `content` text (or parts when images are present) |
| image block (base64 / url) | `image_url` part (data URI / url); 400 if the model has `supports_vision: false` |
| assistant `tool_use` | `tool_calls[{id, type:function, function{name, arguments:json}}]` |
| user `tool_result` | `{"role":"tool", tool_call_id, content}` (text; `is_error` prefixed "Error: ") |
| `tools[]` | `tools[{type:function, function{name, description, parameters}}]` |
| `tool_choice` auto / any / tool / none | `auto` / `required` / `{type:function, function{name}}` / `none` |
| `max_tokens` | `max_completion_tokens` for OpenAI, `max_tokens` for others |
| `stop_sequences`, `temperature`, `top_p` | `stop`, `temperature`, `top_p` |
| `stream: true` | `stream: true` + `stream_options: {include_usage: true}` |
| `cache_control` anywhere | dropped (no meaning there; never changes the reply) |
| `metadata` | dropped |

For OpenAI with tools, send `reasoning_effort: "none"`. OpenAI's chat endpoint
rejects tools together with reasoning, and imo hit this.

**Refused with 400 `invalid_request_error`** (`'<feature>' is not supported for
model '<id>'`): `thinking`, Anthropic server tools (`web_search`, `web_fetch`,
`code_execution`, and any `type`d tool), `document` blocks, `citations`,
`container`, `mcp_servers`, and thinking blocks in history.

**Reply, non-streaming**: `choices[0].message` becomes an Anthropic
`message`. The id is generated (`msg_…`), `model` is the zerolag id,
`content` holds a text block plus `tool_use` blocks (arguments parsed as JSON,
and `{}` when they won't parse), and `stop_reason` maps as `tool_calls`/
`function_call` → `tool_use`, `stop` → `end_turn`, `length` → `max_tokens`,
`content_filter` → `end_turn`. If tool calls are present, the stop reason is
`tool_use` whatever the provider said (some send `stop`).

**Reply, streaming**: provider SSE chunks become the Anthropic event sequence
`message_start` → (`content_block_start` → `content_block_delta`
(`text_delta` / `input_json_delta`) … → `content_block_stop`)* →
`message_delta` (stop_reason, usage) → `message_stop`.
- Tool-call fragments are grouped by `index`. A missing tool-call id is
  generated, stable per index.
- The first content arrives as a text block. A tool call starts a new block.
- Plan 1's `UsageAccumulator` meters the **converted** stream, so metering,
  disconnect handling and exactly-once recording are reused as they are.

**Usage**: `prompt_tokens` includes cached tokens, so `input_tokens =
prompt_tokens − cached`, `cache_read = cached`, `output_tokens =
completion_tokens`. `cached` comes from `prompt_tokens_details.cached_tokens`
or DeepSeek's `prompt_cache_hit_tokens`, and is 0 when neither is present.
Calls routed through OpenRouter are priced at the catalog price × the
OpenRouter provider's `fee_multiplier` (config, default `1.06`), which errs
toward over-charging. A provider's `x-request-id` is passed back as
`request-id` when present. The 600s timeout applies to every provider.

**When a provider sends no usage** (rejects `stream_options`, or omits usage):
the gateway retries once without `stream_options` on a 400 that names it. A
call that ends without usage, including a stream already under way whose
final usage chunk never arrives, is recorded with **estimated** tokens and a
new `estimated` flag on the usage event (Alembic migration 0004). It is never
recorded at $0. The estimate is input = characters sent ÷ 2 + 1,000 per
image, and output = characters received ÷ 2, each rounded up. ÷ 2 deliberately
over-counts Latin text so that non-Latin text isn't badly under-counted.
Estimated events count fully toward the daily cap, and Plan 2's UI will mark
them as estimated.

**Retries** (at most one each, before any byte reaches the caller): a 400
mentioning `stream_options` → retry without it. A 400 mentioning
`reasoning_effort` → retry without it.

**Errors**: provider 4xx/5xx become an Anthropic error body with the provider
status kept, except 401/403: 400 → `invalid_request_error`, 401/403 →
**502** `api_error` "The model provider rejected zerolag's credentials" (a 401
would make the SDK blame the caller's `zlm_` token), 404 → `not_found_error`, 429 → `rate_limit_error`,
5xx → `api_error`. Transport errors → the existing 502. Every outcome is
recorded, as in Plan 1.

### 5.6 `GET /api/models`

Requires login. Returns `[{id, label, provider, tier, enabled, available,
supports_tools, supports_vision, context, input_per_mtok, output_per_mtok}]`,
where `available = enabled and routable`. It reveals no keys and does not say
which keys are set beyond what `available` implies.

## 6. Testing

- Converter unit tests, table-driven, for each mapping row above.
- A recorded OpenAI-format SSE stream (text, then a tool call split across
  fragments, then usage) converts to the exact Anthropic event sequence. The
  official Anthropic SDK's `messages.stream(...).get_final_message()`
  reconstructs the right `tool_use` input through the gateway.
- Routing table tests: direct, OpenRouter fallback, Anthropic and OpenAI never
  via OpenRouter, nothing configured → 400.
- Metering: an OpenAI-format stream is metered once (including client
  disconnect). A no-usage stream records an estimated, non-zero event.
- No real provider calls in the default suite. One opt-in live test against
  OpenAI's small model (`ZEROLAG_LIVE=1`, run only with the user's OK).

## 7. Decided calls (Claude; correct any)

- Model ids are `<provider>/<name>`. Bare names are accepted for Anthropic only.
- Frontier models from every provider are disabled.
- Untranslatable features are refused, not dropped; `cache_control` is the
  one harmless exception.
- Missing usage → a conservative estimate, flagged.
- A provider 401 is reported as zerolag's credential problem, not the
  caller's.

## 8. Left to the builder

Module split inside `proxy/openai_compat/`, how keys are read into
`Settings`, migration for the `estimated` column, exact fixture recordings.
