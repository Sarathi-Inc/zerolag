# Models

Which models the local stack runs, and how a deployment changes them (ADR 0011, ADR 0013 §4). Every model call goes through the model proxy, which allows only what [`deploy/model-proxy/models.yaml`](../../deploy/model-proxy/models.yaml) lists. Every call is priced by [`rates.yaml`](../../deploy/model-proxy/rates.yaml) and metered by the ledger.

| Model | For | Where it runs |
| --- | --- | --- |
| **Claude Sonnet 5.5** (`claude-sonnet-5-5`) | **The chat builder**, behind the alias `builder/builder` | Anthropic's API (hosted) |
| Qwen2.5 0.5B Instruct (`qwen2.5:0.5b`, Apache-2.0) | The examples' agents, and CI | The stack's Ollama |
| nomic-embed-text v1.5 (Apache-2.0) | Knowledge search's embeddings | The stack's Ollama |

## The builder's model

The builder always asks for `builder/builder`, and the deployment decides what answers. It's **Claude Sonnet 5.5**, chosen by the builder evaluation ([`docs/evals/builder.md`](../evals/builder.md)): 19 of 20 in its best round, with every draft valid, for about 20 cents per agent built. The open models tried scored far lower, and running a large model well is a deployment of its own. Revisit the choice when the evaluation is rerun.

**Its key** is in OpenBao, at `model-providers/anthropic`, and only the model proxy reads it.
- **Locally:** put `ANTHROPIC_API_KEY` in the repo's `.env` (git-ignored, `chmod 600`; copy `.env.example`). The stack's `openbao-setup` job stores it in OpenBao each time it runs, piping it in so it never appears in a command line.
- **In production:** store it in OpenBao yourself, then restart the model proxy:

```bash
printf '%s' "$KEY" | bao kv put model-providers/anthropic api_key=-
```

Without a key, the builder answers every turn with "the builder has no key".

**What leaves your infrastructure:** the builder's conversations and the drafts it writes go to Anthropic. Published agents, their runs and their data don't, unless their own specs name a hosted model. The builder UI will say so (#168).

**Changing it:** the proxy speaks two kinds of provider:
- `type: anthropic`, Claude through Anthropic's own SDK;
- `type: openai_compatible`, which covers OpenAI and self-hosted servers. Add `reasoning: true` for OpenAI's current models, which take `max_completion_tokens` and no `temperature`.

To switch, change the `builder` provider and model in `models.yaml`, price it in `rates.yaml`, store its key, and restart the proxy. Run the evaluation first (`uv run python scripts/builder_eval.py --model <provider>/<model>`): a model that misses the bar builds worse agents.

**An agent's own models are separate.** Each spec names the models its steps run on, so the builder's model never decides what a published agent uses.
