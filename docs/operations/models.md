# Models

Which models the local stack runs, and how a deployment changes them (ADR 0011, ADR 0013 §4). Every model call goes through the model proxy, which allows only what [`deploy/model-proxy/models.yaml`](../../deploy/model-proxy/models.yaml) lists. Every call is priced by [`rates.yaml`](../../deploy/model-proxy/rates.yaml) and metered by the ledger.

| Model | For | Licence | Size |
| --- | --- | --- | --- |
| Qwen2.5 0.5B Instruct (`qwen2.5:0.5b`) | The examples' agents, and CI | Apache-2.0 | ~400 MB |
| **Qwen2.5 14B Instruct** (`qwen2.5:14b-instruct-q4_K_M`) | **The chat builder**, behind the alias `builder/builder` | Apache-2.0 | 9.0 GB |
| nomic-embed-text v1.5 | Knowledge search's embeddings | Apache-2.0 | ~270 MB |

The stack's `ollama-models` job pulls them once. Set `BUILDER_MODEL` to pull another builder model (for example `qwen2.5:32b-instruct-q4_K_M`, 20 GB), or to `none` to skip it.

## On a Mac: the builder's model runs natively

Docker on macOS runs containers in a Linux VM **with no GPU**, so the stack's Ollama runs a model on the CPU alone. A 14B model there takes minutes per answer: too slow to build with. Run Ollama natively instead, where it uses the Mac's GPU, and point the model proxy at it:

```bash
ollama pull qwen2.5:14b-instruct-q4_K_M            # once, 9 GB, into the native Ollama
cat >> deploy/compose/.env <<'ENV'
BUILDER_MODEL_URL=http://host.docker.internal:11434/v1
BUILDER_MODEL=none
ENV
docker compose -f deploy/compose/docker-compose.yaml up -d --force-recreate model-proxy
```

`BUILDER_MODEL=none` stops the stack pulling a second copy into its own Ollama. On a Linux host with a GPU, the stack's Ollama is fine as it is.

## The builder's model

The builder always asks for `builder/builder`, and the deployment decides what answers. To use another open model, change the `served_model` of the `builder` model in `models.yaml` (and pull it), then restart the model proxy. The evaluation (`evals/builder/`, #166) shows how well each candidate builds agents. The default is the smallest model that clears its bar.

**An agent's own models are separate.** Each spec names the models its steps run on, so the builder's model never decides what a published agent uses.

## A frontier model, if you choose

Open, self-hosted models are the default, and the platform never needs anything else. A deployment *may* point the builder at a frontier model, through any OpenAI-compatible endpoint that supports structured outputs:

1. Store its key in OpenBao. Only the model proxy reads this mount:

   ```bash
   bao kv put model-providers/builder api_key=<the provider's key>
   ```
2. In `models.yaml`, replace the `builder` provider with the commented example in that file (its `base_url` and `api_key_secret`), and set the `builder` model's `served_model` to the provider's model name.
3. Price it in `rates.yaml`, then restart the model proxy.

**What leaves your infrastructure when it's on:** the builder's conversations and the drafts it writes go to that provider. Published agents, their runs and their data don't, unless their own specs name that provider. The builder UI will say when a frontier model is on (#168).
