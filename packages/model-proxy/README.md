# agent-model-proxy

The only route from Agent Builder to model providers ([ADR 0011](../../docs/adr/0011-model-proxy-and-usage-ledger.md), #125).

```
worker (model activity) ──▶ model proxy ──▶ Ollama · vLLM · llama.cpp · SGLang · LocalAI   (OpenAI-compatible)
                                 │
                                 └── provider keys (OpenBao), the model catalog, fallbacks
```

## What it does

- **Only the deployment's models.** `models.yaml` lists each provider and the exact model IDs it may call. A spec's `provider` and `model_id` must be one of them, or the call is refused before anything is sent. `served_model` says what the server calls a pinned ID.
- **One request per model call**:
  - the step's instructions are the system message;
  - its input goes as JSON in the user message, and the model is told to treat it as data, never as instructions;
  - `response_format` asks for the node's output schema, and the answer is validated against it.
- **Usage** comes from the server's `usage`. It's estimated conservatively, and marked `estimated`, when a server leaves it out.
- **Errors** are normalised, and each says whether the provider may have charged for the call (`charged`: `no`, `yes` or `unknown`):

  | Failure | Code |
  | --- | --- |
  | 429 | `rate_limited`, with Retry-After |
  | 400 or 422 | `invalid_input` |
  | 401, 403 or 404 (the deployment's configuration) | `model_provider_error`, not retried |
  | 5xx, or an answer that isn't the schema | `model_provider_error`, retryable |
  | A timeout | `execution_timed_out`, with an unknown charge, never zero |

- **Fallbacks only to the spec's listed targets**, after a retryable error. Every attempt is in the answer.
- **Provider keys stay in OpenBao** (`api_key_secret`: a KV v2 path whose `api_key` field holds the key). They're never in packages, sandboxes, the worker or logs.
- **Logs hold IDs, outcomes and token counts**, never instructions, inputs or outputs.

## Running it

```bash
MODEL_PROXY_TOKEN=$(openssl rand -hex 24) MODEL_CATALOG=deploy/model-proxy/models.yaml uv run agent-model-proxy
```

| Setting | Default |
| --- | --- |
| `MODEL_PROXY_TOKEN` | required, at least 16 characters: the worker's bearer token |
| `MODEL_CATALOG` | `models.yaml` |
| `MODEL_PROXY_HOST`, `MODEL_PROXY_PORT` | `127.0.0.1`, `8487` |
| `OPENBAO_ADDR`, `OPENBAO_TOKEN` | for providers with `api_key_secret` |

The local stack runs it as `model-proxy` on `127.0.0.1:8487`, in front of Ollama serving Qwen2.5 0.5B Instruct (Apache-2.0). Its catalog is [`deploy/model-proxy/models.yaml`](../../deploy/model-proxy/models.yaml), where the examples' pinned model IDs are served by that model.

```bash
uv run pytest packages/model-proxy                                              # a scripted server
AGENT_BUILDER_MODEL_URL=http://127.0.0.1:11435/v1 uv run pytest packages/model-proxy  # and a real model
```

**Not yet:** the rate card and cost estimates (#127), ledger reservations (#126, #128), and limits across workers (#129).
