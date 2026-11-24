# agent-worker

Runs agent specs as durable **Temporal** workflows: phase 2, [issue #54](https://github.com/Sarathi-Inc/agent-builder/issues/54), [ADR 0005](../../docs/adr/0005-temporal-deployment.md).

The workflow is the same `Interpreter` the in-memory engine uses (`packages/engine`), on a `TemporalRuntime`. Specs therefore behave identically in memory and on Temporal, and a parity test checks that.

## Try it

With the local stack running ([`deploy/compose`](../../deploy/compose/)):

```bash
uv run agent-worker demo
```

This runs the four example agents (including an approval and a signal) with scripted fake executors, and prints a link to each run in the Temporal UI at <http://127.0.0.1:8080>.

## Use it

```python
from temporalio.client import Client
from agent_spec import load_spec
from agent_worker import TemporalEngine, build_worker

client = await Client.connect("127.0.0.1:7233", namespace="dev")
async with build_worker(client, models=my_models, connectors=my_connectors):
    engine = TemporalEngine(client, load_spec("examples/invoice-reminders.yaml"))
    run = await engine.start({"customer_id": "c_1"}, idempotency_key="req-42")
    # run.status == waiting; run.pending[0] holds the approval's token and payload hash
    run = await engine.approve(
        run.execution_id,
        "approve",
        token=...,
        decision="approved",
        approver="u_1",
        role="finance_manager",
        payload_hash=...,
    )
```

`TemporalEngine` has the same interface as the in-memory `Engine` (`start`, `get`, `approve`, `signal`, `cancel`, `reconcile`), but its methods are async.

## How runs map onto Temporal

| Agent run | Temporal |
| --- | --- |
| Execution ID | Workflow ID. An idempotency key gives a stable ID, so a duplicate admission joins the existing run (#14). |
| Model, connector and emit calls | Activities `agent.model`, `agent.connector` and `agent.emit`, with one Temporal attempt each. Retries follow the spec's `retry_policy` and are journaled by the interpreter, with backoff on durable timers. |
| `parallel` branches and `foreach` items | Run concurrently, up to `max_concurrency`, behind the `concurrent-scopes-v1` patch. Runs that started earlier keep running one at a time. Each call reserves its budget before it starts (§14). |
| Approvals and signals | Workflow Updates. Validators apply the shared rules (`agent_engine.signals`) to a copy of the record, so bad tokens, roles, hashes and late decisions are rejected without changing the run. |
| Wait deadlines, approval expiry | Durable timers |
| A side-effecting call with an unknown outcome (activity timeout or worker crash) | The run moves to `needs_reconciliation`, and the call is not retried (§10, #15). The `reconcile` update settles it. |
| Cancel | Temporal workflow cancellation; the record shows `cancelled` |
| Status | The `record` query |
| Tenant and principal (#76) | `TemporalEngine(..., context=RunContext(tenant_id, principal_id))`. Stored on the record and passed to every activity beside the agent's data, never inside it. Idempotency keys are scoped per tenant, and an engine sees only its own tenant's runs (any other looks like `ExecutionNotFound`). The tenant ID is the only identity in the clear in Temporal: the `AgentTenantId` search attribute, registered with `register_search_attributes` (deploy/compose does it for `dev`). |

## Tests

`uv run pytest packages/worker` runs on the Temporal SDK's **time-skipping test server**, with no Docker needed; it is downloaded on first use. Test workers run with no workflow cache (`max_cached_workflows=0`), so every workflow task replays the full history, and the suite doubles as a determinism check. They cover:

- the four example specs end to end, plus parity with the in-memory engine;
- approval validation (token, role, payload hash, decision, duplicates);
- approval expiry and wait timeouts on durable timers (days, skipped instantly);
- retries with backoff, and non-retryable errors;
- idempotent admission, survival across a worker restart (#13, #17), reconciliation of an unknown side effect (#15), cancellation, and node timeouts.

## Large payloads

Workflow history should hold compact metadata only (§9). `data_converter(store, threshold=...)` adds a payload codec that moves any payload over the threshold (64 KiB by default) to S3-API object storage. History keeps only `{ref, digest, size}`. This covers activity inputs and outputs, the workflow's input and result, and update arguments, with no change to workflow code.

```python
from temporalio.client import Client
from agent_worker import S3ObjectStore, data_converter

store = S3ObjectStore(
    "agent-payloads",
    endpoint_url="http://127.0.0.1:8333",
    access_key="local-access-key",
    secret_key="local-secret-key-only",
)
client = await Client.connect(
    "127.0.0.1:7233", namespace="dev", data_converter=data_converter(store)
)
```

Clients and workers **must use the same converter**: a worker built from this client does so automatically.

- **Integrity:** objects are stored under their SHA-256 (`payloads/sha256/<hex>`). On read the digest and size are checked, and a mismatch or a missing object raises `PayloadIntegrityError`. Wrong data never reaches a run.
- **Deduplication:** identical payloads are stored once, but only when encryption is off. Encryption uses a fresh nonce every time, so with it on, every copy is stored.
- **Not yet:** per-tenant key prefixes, retention and deletion arrive with the tenant model in phase 3 (#68).

### Per-tenant payload storage (#68)

A tenant's runs carry its ID in their workflow ID (`exec_t<tenant>_…`, `ingest_t<tenant>_…`; see `agent_worker.ids`). Temporal hands the workflow ID to the codec on every path (client, workflow and activity) as its *serialization context*, so the offloading codec:

- stores a tenant's large payloads under `tenants/<tenant>/payloads/sha256/<hex>`, deduplicated within that tenant only;
- **refuses a reference to another tenant's payload**, or to anything outside payload storage, so a forged reference in history can't read across tenants;
- still reads payloads under the shared `payloads/` prefix: runs without a tenant use it, and runs from before #68 keep working.

The tenant always comes from the workflow ID, which platform code sets from trusted context, never from payload content. Tenant deletion removes a tenant's payloads with the rest of `tenants/<tenant>/`, and the `Retention` workflow expires old ones (see [data deletion](../../docs/operations/data-deletion.md)). The codec server decodes every tenant's payloads (`any_tenant`), because the Temporal UI doesn't say which run a payload is from; it's operator-only, behind its token, and audited.

## Encryption

Temporal and the object store hold **only ciphertext** (ADR 0005, rule 5). Pass a key service to `data_converter`:

```python
from agent_worker import OpenBaoTransit, data_converter

keys = OpenBaoTransit("http://127.0.0.1:8200", token, key="payload-codec")
converter = data_converter(store, keys=keys)  # encrypt first, then offload
```

- **Envelope encryption:** OpenBao's transit engine issues data keys, and payloads are encrypted locally with **AES-256-GCM**. Each payload carries its *wrapped* data key, so OpenBao never sees payload contents.
- **Key use:** a data key is reused for up to 10,000 payloads or 10 minutes. Unwrapped keys are cached for at most **5 minutes**, so retiring a key version takes effect within that window, not at the next restart.
- **Tamper detection:** a changed ciphertext, or a payload encrypted with another key, fails authentication with `PayloadDecryptionError`.
- **Rotation:** rotate the transit key (`bao write -f transit/keys/payload-codec/rotate`). New payloads use the new version, and old runs stay readable until you retire old versions with `min_decryption_version`. Retirement takes effect within the 5-minute cache window.
- **Strict by default:** decoding **refuses unencrypted payloads**, so someone able to write history or the object store can't swap ciphertext for plain text. While runs that started *before* encryption was turned on finish, pass `allow_plaintext=True` to `data_converter`, then remove it.
- **Errors:** every malformed or undecryptable payload raises `PayloadDecryptionError`. An unreachable or slow OpenBao raises `KeyServiceUnavailable`.

**Reading payloads in the Temporal UI.** The UI shows ciphertext unless it's connected to a codec server:

```bash
agent-worker codec-server --token "$CODEC_TOKEN"   # authenticated; audit log on stdout
agent-worker codec-server --allow-anonymous        # local stack only; refuses non-localhost binds
```

Set `TEMPORAL_CODEC_ENDPOINT=http://127.0.0.1:8081` for the UI (in `deploy/compose/.env`). The codec server:
- requires a bearer token (constant-time comparison), unless run in anonymous mode on localhost;
- writes one JSON **audit** line per request, including rejected ones: time, client, namespace, payload count and outcome (§17);
- serves `/decode` only;
- rejects bad or oversized bodies, and drops clients that stall;
- answers 400 for undecodable data, 503 for an OpenBao or storage outage, and 504 for a decode past the time limit, which is then cancelled;
- allows only the configured UI origins (default: `http://127.0.0.1:8080` and `http://localhost:8080`; add others with `--ui-origin`).

The OpenBao token comes from `--openbao-token`, then `OPENBAO_TOKEN`, then `OPENBAO_DEV_TOKEN` (the local stack's setting).

## Connector operation journal

Every **side-effecting** connector call is journaled durably (§10), so a write is never blindly repeated:

```
prepared ──► submitted ──► confirmed
                 │    └──► failed
                 └──────► uncertain ──► reconciling ──► confirmed | failed
                                  └───────────────────► manual_review
```

- **Before calling the provider**, the activity looks up the operation:
  - **confirmed**: return the stored result, with no second call;
  - **failed**: report the same failure;
  - **submitted**, meaning an earlier attempt never recorded its outcome (the worker died mid-call): mark it **uncertain** and stop.
- **Otherwise**, it records the intent (`prepared`), then `submitted`, calls the provider, and records `confirmed` (with the response and the provider's ID), `failed` (a definitive provider error), or `uncertain` (anything else).
- **An uncertain outcome** moves the run to `needs_reconciliation`. After an operator's `reconcile`, the workflow runs `agent.settle_operation`, which records the decision in the journal (behind the `operation-journal-v1` patch).
- **The operation ID and the provider idempotency key** both include a hash of the exact request, so a changed request is a new operation (§10). Every status change is a compare-and-set, so two workers can't both advance one operation.
- **Read-only calls** are not journaled.

```python
from agent_worker import build_worker
from agent_worker.journal import PostgresOperationJournal

journal = await PostgresOperationJournal.connect(
    "postgresql://platform:...@127.0.0.1:5432/platform"
)
async with build_worker(client, connectors=my_connectors, journal=journal):
    ...
```

The table (`connector_operations`) lives in the platform database, which is separate from Temporal's (ADR 0005). It comes from a migration ([`platform-db`](../platform-db/), #74), so run `uv run platform-db migrate` first; the journal refuses to connect to a database that hasn't been migrated. Operations are tenant-owned under row-level security (ADR 0007): each one runs inside its tenant, taken from `ConnectorCall.tenant_id`, and the PostgreSQL journal refuses an operation without one. The tenant and principal come from the run's trusted context (#76). Tenant and connection IDs are columns already, filled from trusted context once phases 3 and 4 exist.

## Knowledge ingestion

Uploaded documents are ingested by their own durable workflow (`KnowledgeIngestion`, task queue `knowledge-ingestion`), separate from agent runs (§12, ADR 0008, #78):

```python
from agent_worker.knowledge.activities import Ingestion, KnowledgeActivities, build_knowledge_worker
from agent_worker.knowledge.parser import TikaParser
from agent_worker.knowledge.scanner import ClamdScanner

acts = KnowledgeActivities(
    store=knowledge_store, objects=s3, scanner=ClamdScanner(), parser=TikaParser()
)
async with build_knowledge_worker(client, acts):
    version = await Ingestion(client, knowledge_store, s3).upload(
        tenant_id, source_id, data, filename="handbook.pdf"
    )
```

```
queued → scanning → parsing → chunking → embedding → indexing → ready      (or failed)
```

- **Upload:** the original goes to object storage under `tenants/<tenant>/knowledge/<source>/v<n>/original`, and a new version is recorded. Uploading the same bytes again returns the existing version. There's one workflow per tenant, source, version and pipeline version (`pipeline-v1+chunker-v1`).
- **Scan first:** ClamAV (`clamd`, over its `INSTREAM` protocol) checks the file before any parser sees it. Malware fails the version with reason `malware`, and the file is quarantined, never parsed. If the scanner is down, the step waits and retries; nothing is indexed unscanned.
- **Parse in Tika:** Apache Tika returns XHTML, read into headings, paragraphs, list items and table cells, with page numbers for paged formats. Corrupt or unsupported files fail with `unparseable`.
- **Chunk (`chunker-v1`):** chunks never cross a heading and record their heading path and page. They're about 500 tokens with roughly 50 tokens of overlap, and the chunker is deterministic.
- **Embed (`GenerationIndexer`, #79):** each chunk, prefixed by its headings, is embedded through the OpenAI-compatible `/v1/embeddings` API (`OpenAIEmbeddings`: Ollama locally, TEI or vLLM in production). Model profiles give the vector size and the prefixes a model expects (`nomic-embed-text:v1.5`, 768, is the default; `bge-m3`, 1,024, the multilingual alternative). Vectors go into every generation that needs them: the tenant's active one, and any being built. An embedding outage waits and retries.
- **Ready, atomically:** the version becomes ready and the source's `active_version` in one transaction. An older version that finishes late never takes over, and **a failed version never replaces what retrieval serves.**
- **Safe to retry:** every step is a compare-and-set on the version's status, and skips work already done. Contents and chunks never pass through Temporal history: the workflow carries only IDs. The stored file's SHA-256 is checked before scanning and parsing.

### Index generations: changing the embedding model

A **generation** is one model (and vector size) applied to one chunker version's chunks. A tenant's first upload creates its active generation. To change models without downtime:

```python
from agent_worker.knowledge.activities import start_reindex

generation = await start_reindex(client, index_store, tenant_id, model="bge-m3", dimensions=1024)
```

1. The new generation is **built beside** the active one by the `KnowledgeReindex` workflow, in batches. Uploads that arrive meanwhile are embedded into both.
2. Once every served chunk has a vector, it **switches** in one transaction (`activate=False` leaves the switch to you: `index_store.activate(tenant_id, generation.id)`). Switching to an incomplete generation is refused.
3. The old generation is **retired, not deleted**, so rolling back is the same one-step switch. `index_store.drop()` deletes a retired generation's vectors when you no longer need it.

Vectors are stored in pgvector with an HNSW index (cosine distance) per supported size, 768 and 1,024. A new size needs a migration that adds its index. A new chunker version re-ingests documents (it's part of the pipeline version), rather than re-embedding old chunks.

### Search: permission-filtered and hybrid

```python
from agent_worker.knowledge.search import KnowledgeSearch
from platform_db.retrieval import KnowledgeRetriever

search = KnowledgeSearch(KnowledgeRetriever(db), index_store, {"nomic-embed-text:v1.5": embeddings})
result = await search.search(tenant_id, principal_id="alice", query="refund window", top_k=8)
for hit in result.hits:
    hit.text, hit.heading_path, hit.citation  # source, version, chunk and page
```

- **Hybrid:** vector search (pgvector HNSW, cosine, in the tenant's active generation, with the query embedded by that generation's model) and keyword search (PostgreSQL full-text, `websearch_to_tsquery`), merged with Reciprocal Rank Fusion (k = 60).
- **Permissions are applied twice (acceptance #28).** First, inside the query: both searches only consider chunks of the active, ready version of a live source whose access list holds the caller or `*`, within the tenant (RLS). A forbidden chunk therefore can't take a candidate slot, however close it is; `hnsw.iterative_scan = relaxed_order` keeps the index scanning until enough permitted rows are found. Second, in code: `authorize()` re-reads the sources' access lists and drops anything the caller can't read, before results reach a model. `dropped` counts any disagreement, which is logged as an error.
- **Degrades, doesn't fail:** with no generation yet, or the embedding server down, search falls back to keywords (`keyword_only=True`).
- **Knowledge only:** memory is a separate domain (`platform_db.memory`) and is never returned here.
- **Citations:** each hit names its source, version, chunk and page. `platform.knowledge.search` (#81) records them on the run.

## Memory and knowledge actions

`PlatformActions` runs the built-in `platform` connector's actions (`knowledge.search`, `memory.read`, `memory.write`; ADR 0008, #81) in the worker, against the platform database:

```python
from agent_worker.platform_actions import PlatformActions

platform = PlatformActions(
    memory=MemoryStore(db),
    search=KnowledgeSearch(KnowledgeRetriever(db), index_store, models),
    embeddings=OpenAIEmbeddings(url, NOMIC_EMBED_TEXT),  # memory.read with a query (#220)
)
async with build_worker(client, models=my_models, platform=platform):
    ...
```

- The **tenant and caller** come from the run's context, and the **agent's policy** (memory categories and retention, knowledge sources and `top_k`) from the spec. Both ride beside the call's data, which can only narrow them. A run without a tenant and principal gets `not_authorized`.
- **Search** is limited to the spec's sources and permission-filtered twice (#80), so a document the caller can't read never reaches the model (acceptance #28). Results and citations become the node's output, so the sources a run used are recorded on it.
- **Memory writes** carry the call's operation ID, so a retried write is stored once. They aren't external side effects, so they don't go through the operation journal.

## Real models

Model steps go through the model proxy ([`packages/model-proxy`](../model-proxy/), ADR 0011, #125), the only route to model providers:

```python
from agent_worker.models import ProxyModels

worker = build_worker(client, models=ProxyModels("http://model-proxy:8487", proxy_token),
                      connectors=connectors, ...)
```

- **Each call carries its trusted context:** tenant, principal, execution, node, attempt. It also carries the spec's fallbacks, which the proxy is limited to.
- **The output is the model's answer parsed against the node's schema**, checked by the proxy and again by the interpreter. The usage it reports goes on the run's journal.
- **Errors keep their canonical codes**, so the spec's retry policy applies as for any call:
  - `rate_limited` waits for the provider's Retry-After;
  - `model_provider_error` is retryable when the policy lists it.

  A model call has no side effects, so an unknown outcome is a plain failure here. What it may have cost is the ledger's business (#126-#128).
- **`TemporalEngine(..., settle_timeout=...)`** sets how long `start`, `approve` and `signal` wait for a run to settle. Real models can take tens of seconds on modest hardware.

### Paying for calls: the rate card and the ledger (#127)

```python
from agent_engine.rates import RateCard
from platform_db.ledger import Ledger

rates = RateCard.parse(yaml.safe_load(open("deploy/model-proxy/rates.yaml")))
worker = build_worker(client, models=ProxyModels(...), ledger=Ledger(db), ...)
engine = TemporalEngine(client, spec, rate_card=rates, context=context, ...)
```

- **Admission pins the rate card.** A spec using a model the card doesn't price is `SpecNotValid`. The run keeps that card's prices whatever the card says later, and its `admitted` event names the version.
- **Each call is estimated before it starts**:
  - a model call: input bytes ÷ 3 as tokens, plus its `max_output_tokens`, at the dearest of its model and fallbacks;
  - a connector call: its per-call price.

  The interpreter holds the estimate against the run's `max_cost_credits` and `foreach` budgets, so parallel branches can't spend the same remaining budget (acceptance #20).
- **Each call is then held on the tenant's account**: the owner pays. An account that can't cover it is `budget_exceeded`, and nothing is sent (#34). After the call, the activity:
  - settles the actual cost, from the provider's reported tokens, and releases the rest;
  - or releases the hold if the call was refused before it ran;
  - or keeps the full hold pending if the outcome is unknown, never zero (#32, reconciled in #128).
- **What a run may still be charged after a limit or a cancellation** is at most what's held: no call starts without its hold.
- **Providers' shared limits** (`build_worker(..., limits=ProviderLimits(db))`, #129): a model call first takes a slot under its provider's concurrency and rate limits. Over a limit, it's `rate_limited` with a retry-after, before anything is held or sent. The spec's retry policy applies.

## Real connectors

Catalog connectors run through `CatalogConnectors` (also available as `PieceConnectors`), the connector executor (ADR 0009 §4-6, #101, #102). Pieces go through the piece runtime ([`runtime/piece-runtime`](../../runtime/piece-runtime/)). MCP connectors go to their MCP servers, over streamable HTTP or stdio, as described in [`connectors/mcp`](../../connectors/mcp/):

```python
from agent_connections import ConnectionService, OpenBaoKV
from agent_spec.catalog import load_catalog
from agent_worker.connectors import CatalogConnectors, PieceRuntimeClient
from agent_worker.mcp_connectors import McpServer

catalog = load_catalog("connectors/catalog")
connections = ConnectionService(db, OpenBaoKV(bao_addr, bao_token), catalog)
connectors = CatalogConnectors(
    catalog=catalog,
    connections=connections,
    runtime=PieceRuntimeClient("http://piece-runtime:8484", runtime_token),
    pieces=CatalogConnectors.pieces_from_lock("connectors/pieces.lock"),
    objects=object_store,  # files pieces write land under tenants/<tenant>/connector-files/
    mcp_servers={"notes": McpServer(transport="http", url="https://notes.internal/mcp")},
)
worker = build_worker(client, connectors=connectors, journal=journal, ...)

# Admission: the run's trusted context binds each spec connector to a connection,
# checked before the run starts (same tenant, active, right connector, usable by the principal).
engine = TemporalEngine(client, spec, catalog=catalog, connections=connections,
                        context=RunContext(tenant, principal, connections={"mail": connection_id}))
```

- **Bindings come from trusted context only** (acceptance #22). The spec can't name a connection, the validator rejects `connection_id` in node mappings, and a `connection_id` in the run input has no effect. Each call carries the bound connection beside its data.
- **The credential is fetched inside the activity**, just in time, and sent to the runtime for that call only. It's never part of the activity's input or result, an error, a log line or the trace, so it never reaches workflow history (acceptance #23). Outputs and messages are scrubbed of it anyway, in case a provider echoes it back.
- **Errors:**
  - A 401, or a connector's catalog override such as Resend's 400 for a bad key, is `not_authenticated`, and the connection moves to `needs_reauth`.
  - A 429 is `rate_limited`. The retry waits at least the provider's `Retry-After`, up to an hour.
  - Permanent errors (`invalid_input`, `not_authenticated`, `not_authorized`, `connection_required`, …) can't be listed as retryable: the validator refuses them (`permanent_error_retried`).
- **Writes:** our idempotency key goes to pieces that have a prop for it (`idempotency_prop` in the catalog). A write that may have reached the provider (a timeout, a 5xx, a dropped connection) is an **unknown outcome**: the operation journal marks it uncertain, and it isn't retried until it's reconciled. A failure the runtime knows was never sent, or a 4xx, is a plain failure.

### Runs from a package, pieces in the run's sandbox (#115)

In production a run executes a **verified agent package** ([`packages/packaging`](../packaging/)), and its pieces run in **the run's own sandbox** ([`packages/sandbox`](../sandbox/), ADR 0010 §7):

```python
from agent_worker.sandboxes import SandboxLauncher

sandboxes = SandboxLauncher("http://127.0.0.1:8485", launcher_token)
connectors = CatalogConnectors(catalog=catalog, connections=connections, pieces=pieces,
                               sandboxes=sandboxes)
worker = build_worker(client, connectors=connectors, sandboxes=sandboxes, ...)

engine = await TemporalEngine.from_package(
    client, "registry.internal/acme/issue-escalation@sha256:…",
    public_key=package_public_key, catalog=catalog, connections=connections, context=context,
)
```

- **The spec is the package's.** `from_package` checks the signature, by digest, and that the package is whole, then uses the spec inside it. An unsigned, tampered or tag-only package is `SpecNotValid`, and nothing runs.
- **The package is recorded:** `record.package`, the `admitted` trace event, and every connector call carry its digest-pinned reference.
- **Each piece call gets the run's sandbox** from the launcher (created on first use, idempotent per execution) and calls the piece host in it through the gateway. The credential still goes per call, as an access token only. A worker with `sandboxes` refuses piece calls from a run without a package, and without `sandboxes` pieces run in the shared runtime: that's for development and tests.
- **A sandbox lost mid-call** (the gateway's 502) is, for a write, an unknown outcome, journaled as uncertain. One that was never reached (503) is a failure nothing was sent for, so it's retried as usual. A sandbox replaced between calls, say after the idle timeout while the run waited for an approval, loses nothing: it owns no state.
- **When the run ends**, including by cancellation, the workflow releases its sandbox in a final activity (`agent.release_sandbox`, behind the `sandbox-release-v1` patch). The launcher's idle timeout collects it if that never happens.
- **The package's base is slim:** `docker build --target base` builds the runtime without any pieces, and the package adds only its own pieces.

- **stdio MCP servers run in the run's sandbox too**, each from the signed image its package pins ([`connectors/mcp`](../../connectors/mcp/)), and the worker calls them through the gateway. With `sandboxes`, the worker refuses to start one itself. HTTP MCP servers are still reached directly.

## Replay tests: keeping in-flight runs safe

A run can be in flight for days, for example waiting for an approval. When the workflow code changes, Temporal replays each run's history against the new code, and the new code must make **the same decisions in the same order**. `tests/test_replay.py` checks that for the recorded scenarios in `tests/histories/`. The `*_v1` files are runs recorded before concurrent scopes and schema 0.2.0. The rest are current: happy paths, a failure path, retries, approval approved, rejected and expired, reconciliation, cancellation, signals, and wait timeouts. A change that would break in-flight runs fails CI with a `NondeterminismError`.

When a change is **meant** to alter the workflow's steps:

1. Keep the old behaviour for runs already in flight: `if workflow.patched("my-change-id"): new() else: old()`.
2. Re-record the histories: `uv run python packages/worker/tests/record_histories.py`.
3. Keep the old histories as well (rename them, for example `invoices_approved_v1.json`), so the old branch stays covered. Remove the patch only once no run that started before it can still be open.

Changes to activities, executors, the CLI or the client don't affect replay. Changes to the interpreter or `TemporalRuntime` do.

## Not yet

- Credit reservations use a cost estimate of 0 until the model proxy supplies real estimates (phase 7). Connector-call and token limits are reserved strictly now.
- In production, the UI must sit behind platform login, so it can pass the user's token to the codec server (phase 6).
- There are no real model or connector executors yet: phases 4 and 7.
