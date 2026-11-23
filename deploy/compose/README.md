# Local development stack

Every open-source service the platform needs, on your machine with one command ([ADR 0005](../../docs/adr/0005-temporal-deployment.md), [ADR 0006](../../docs/adr/0006-open-source-dependencies.md)). Requires Docker with Compose v2.

```bash
docker compose -f deploy/compose/docker-compose.yaml up -d      # start (first run pulls images)
docker compose -f deploy/compose/docker-compose.yaml ps -a      # status
docker compose -f deploy/compose/docker-compose.yaml down       # stop, keep data
docker compose -f deploy/compose/docker-compose.yaml down -v    # stop and delete all data
```

Unit and workflow tests **don't** need this stack: CI uses the Temporal SDK's in-process test environment. Use the stack to run workers locally and explore runs in the Temporal UI.

## What runs

| Service | Address on your machine | What it's for |
| --- | --- | --- |
| Temporal server 1.32.2 | `127.0.0.1:7233` (gRPC) | Orchestration. Namespace `dev`, 4 history shards. |
| Temporal web UI 2.58.1 | <http://127.0.0.1:8080> | Browse workflows and their histories |
| Temporal's PostgreSQL 18.7 | internal only | Temporal persistence and visibility (`temporal`, `temporal_visibility`) |
| Platform PostgreSQL 18 + pgvector 0.8.7 | `127.0.0.1:5432`, database `platform` | Platform data: tenants, the operation journal, memory and knowledge. Apply the schema with `uv run platform-db migrate`. |
| SeaweedFS 4.53 (S3 API) | `http://127.0.0.1:8333`, bucket `agent-payloads` | Large payloads kept out of workflow history (#55) |
| OpenBao 2.7.2 (dev mode) | `http://127.0.0.1:8200` | Secrets: the `payload-codec` transit key (#57), and connection secrets in the `connections` KV v2 mount under the `connections-worker` policy (#99), and the `agent-packages` signing key (ECDSA P-256, not exportable) under the `agent-packages-signer` policy (#112, [`deploy/openbao`](../openbao/)) |
| Apache Tika 4.2.0 | `http://127.0.0.1:9998` | Parses uploaded documents for knowledge ingestion (#78). Read-only filesystem, CPU and memory limits. |
| ClamAV 1.5.4 (`clamd`) | `127.0.0.1:3310` | Scans every upload before it's parsed (#78). The first start downloads signatures, which takes a minute or two; wait for it to be healthy. |
| Piece runtime (Node 22.23.4) | `http://127.0.0.1:8484` | Runs vetted Activepieces piece actions for connectors (#100, [`runtime/piece-runtime`](../../runtime/piece-runtime/)). Built from source by compose: the build fails unless every bundle matches `connectors/pieces.lock`. Read-only, no capabilities. Apache-2.0; the pieces are MIT. |
| Zot 2.1.23 (OCI registry) | `127.0.0.1:5050` (not 5000, which macOS uses) | Signed agent packages and the sandbox runtime image (ADR 0010, #112, [`packages/packaging`](../../packages/packaging/)). No authentication: local only. Apache-2.0. |
| Sandbox launcher | `http://127.0.0.1:8485` (bearer `LAUNCHER_TOKEN`) | Creates one sandbox per execution from a verified package, and destroys it (ADR 0010, #113, [`packages/sandbox`](../../packages/sandbox/)). The only service with the Docker socket. Tier: `runc` with a recorded shared-kernel acceptance, since laptops have no gVisor. |
| Sandbox gateway | `http://127.0.0.1:8486` | How the worker reaches a sandbox: `/sandboxes/<id>/v1/run` and `/healthz` only. No socket, no secrets, not root. |
| Keycloak 26.8.2 | `http://127.0.0.1:8180` (admin: `admin` / `KEYCLOAK_ADMIN_PASSWORD`) | The identity provider (ADR 0012, #137), in development mode, with the `agent-builder` realm imported. alice (password `alice-local-only`) is a member of the `acme` organisation with every role. Apache-2.0. |
| Gateway | `http://127.0.0.1:8480` | The single entry point: OIDC tokens and API keys, every request audited ([`packages/gateway`](../../packages/gateway/)). Map an organisation to a tenant first: `platform-db create-tenant`, then `platform-db map-identity`. |
| Worker | | `agent-worker serve` ([`serve.py`](../../packages/worker/src/agent_worker/serve.py)): runs agents. Models go through the model proxy and costs through the ledger. Connector pieces run in the shared piece runtime (development only). |
| Jaeger 2.22 | `http://127.0.0.1:16686` | Traces (#38): one per request, across the gateway, Temporal, the worker and the model proxy ([`packages/telemetry`](../../packages/telemetry/)). In memory. Apache-2.0. |
| OpenTelemetry Collector 0.164 | `127.0.0.1:4318` (OTLP/HTTP) | Receives every service's spans and sends them on to Jaeger, deleting any authorization or cookie header on the way ([`deploy/otel/collector.yaml`](../otel/collector.yaml)). Apache-2.0. |
| Builder UI | `http://127.0.0.1:3000` | The chat builder's web app (ADR 0013 §7, #167): Next.js, sign-in with Keycloak (PKCE), calling only the REST API ([`apps/builder-ui`](../../apps/builder-ui/)). MIT. |
| Builder model | | Claude Sonnet 5.5, hosted, for the chat builder (ADR 0013, #166). Put `ANTHROPIC_API_KEY` in the repo's `.env`; `openbao-setup` stores it in OpenBao ([models](../../docs/operations/models.md)). |
| `platform-migrate` | | Applies the platform database's migrations, then exits. The same image (`deploy/platform`) runs the gateway and the worker. |
| Model proxy | `http://127.0.0.1:8487` (bearer `MODEL_PROXY_TOKEN`) | The only route to model providers (ADR 0011, #125, [`packages/model-proxy`](../../packages/model-proxy/)). Its catalog is [`deploy/model-proxy/models.yaml`](../model-proxy/models.yaml): Ollama serving Qwen2.5 0.5B Instruct (Apache-2.0), which `ollama-models` pulls. |
| Egress proxies | none (one per sandbox, on its own network) | Each sandbox's only way out: Smokescreen allowing just its package's hosts, over HTTPS, and never private, loopback or metadata addresses (ADR 0010 §6, #114, [`deploy/egress`](../egress/)). `egress-image` builds the image; the launcher starts one next to each sandbox, on the `agent-builder-egress` network it creates. `docker logs ab-egr-<sandbox id>` shows each decision. MIT. |
| Ollama 0.40.15 | `http://127.0.0.1:11435` (not 11434, so a native Ollama can keep its port) | Embeddings for knowledge (#79), through the OpenAI-compatible `/v1/embeddings` API. `ollama-models` downloads `nomic-embed-text:v1.5` (about 270 MB) once. |

The one-off jobs `temporal-schema`, `temporal-namespace`, `seaweedfs-bucket` and `openbao-setup` prepare the services and then exit with code 0. They're safe to run again.

All ports bind to `127.0.0.1`. Nothing is exposed to your network.

## Local credentials

These defaults are for a laptop only. Override any of them in a `.env` file next to `docker-compose.yaml`:

| Variable | Default |
| --- | --- |
| `TEMPORAL_DB_USER` / `TEMPORAL_DB_PASSWORD` | `temporal` / `temporal-local-only` |
| `PLATFORM_DB_USER` / `PLATFORM_DB_PASSWORD` | `platform` / `platform-local-only` |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | `local-access-key` / `local-secret-key-only` |
| `OPENBAO_DEV_TOKEN` | `dev-root-token-local-only` |
| `PIECE_RUNTIME_TOKEN` | `piece-runtime-local-only-token` |
| `LAUNCHER_TOKEN` | `launcher-local-only-token` |
| `MODEL_PROXY_TOKEN` | `model-proxy-local-only-token` |
| `PAYLOAD_BUCKET` | `agent-payloads` |

## Things to know

- **OpenBao runs in dev mode:** in memory, unsealed, with a fixed root token. Its data, **including the `payload-codec` key**, is lost when the container restarts, and `openbao-setup` creates a new key. Runs encrypted before the restart can't be read afterwards. **Decision (#57): the local stack stays in dev mode.** Local runs are disposable, and a persistent, sealed OpenBao would need an unseal step on every start. Never use dev mode anywhere else: production OpenBao uses persistent storage and auto-unseal.
- **Decrypted payloads in the UI:** run `uv run agent-worker codec-server --allow-anonymous`, and start the UI with `TEMPORAL_CODEC_ENDPOINT=http://127.0.0.1:8081` (put it in `deploy/compose/.env`).
- **History shards are fixed when the cluster is created** (ADR 0005). Changing `NUM_HISTORY_SHARDS` needs `down -v` locally, and a new cluster in production.
- **Startup noise:** for a few seconds after start, the Temporal server logs `shard status unknown` while it claims its shards. That's expected and stops on its own.
- **Upgrading Temporal:** bump `temporalio/server` and `temporalio/admin-tools` together, and replace `temporal/config.yaml` with `config/docker.yaml` from the matching Temporal release. Then run `up -d`: `temporal-schema` applies any new schema versions.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yaml` | The stack, and the inventory of services with their licences (ADR 0006) |
| `temporal/config.yaml` | Temporal's own server config template for v1.32.2, vendored unchanged (MIT) |
| `temporal/dynamicconfig.yaml` | Temporal dynamic config (server defaults for now) |
