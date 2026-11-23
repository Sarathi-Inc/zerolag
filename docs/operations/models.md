# Models

Which models the local stack runs, and how a deployment changes them (ADR 0011, ADR 0013 §4). Every model call goes through the model proxy, which allows only what [`deploy/model-proxy/models.yaml`](../../deploy/model-proxy/models.yaml) lists. Every call is priced by [`rates.yaml`](../../deploy/model-proxy/rates.yaml) and metered by the ledger.

| Model | For | Where it runs |
| --- | --- | --- |
| **Claude Sonnet 5.5** (`claude-sonnet-5-5`) | **The chat builder**, behind the alias `builder/builder` | Anthropic's API (hosted) |
| **Claude Haiku 5.5** (`anthropic/claude-haiku-5-5`) | **Agents' model steps, by default** (#199) | Anthropic's API (hosted) |
| Qwen2.5 0.5B Instruct (`qwen2.5:0.5b`, Apache-2.0) | The examples' agents, working offline, and CI | The stack's Ollama |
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

## The agents' model

The builder offers agents the models in `rates.yaml`, **in that file's order, and uses the first** unless the request names another (the `spec-format` skill, 1.4.0). The first is **Claude Haiku 5.5**: fast, cheap and good at the one small job a model step does. Before it, agents ran on the stack's Qwen2.5 0.5B on a CPU: about 90 seconds a step, and wrong answers (a refund complaint labelled neutral). On Haiku, the same classifier answers correctly in 3 to 7 seconds, for about 0.00007 credits ($0.00007) a run.

**How it's called** is set per model in `models.yaml`, because a model step isn't the builder:
- `effort: low` and `thinking: disabled`: a step does one job, and thinking would count against the agent's own token limit;
- `min_output_tokens: 0`: it gets the tokens the step asks for (the builder's model gets at least 32000, to think);
- `fallbacks: false`: Haiku 5.5 has no server-side fallback;
- `context_window: 100000`: Haiku 5.5 costs $0.10 / $0.50 per million tokens for prompts up to 100K, and five times that above. Holding the window there keeps every call at the rate the rate card says.

It uses **the same key** as the builder (`model-providers/anthropic`).

**What leaves your infrastructure:** a step's instructions and input go to Anthropic. An agent that must not send its data out can name `local/qwen2.5:0.5b` (ask the builder for it), or a self-hosted model the deployment adds.

**Moving an existing agent to it:** open its builder session and ask *"use the default model"*. That makes a new version (for example 1.1.0); publish it, and new runs use it.
