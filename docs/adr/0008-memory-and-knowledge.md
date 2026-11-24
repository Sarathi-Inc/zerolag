# 0008. Memory and knowledge: access, parsing and embeddings

- Status: accepted
- Date: 2026-11-16
- Issue: [#73](https://github.com/Sarathi-Inc/agent-builder/issues/73)

## Context

The spec has `memory` and `knowledge` policies and permissions (§6), and §12 sets the rules for both:
- **memory:** small approved facts, scoped, retained and deletable;
- **knowledge:** asynchronous ingestion, permission-filtered retrieval, and index generations.

The spec has **no node type** for using them. Phase 3 also needs a document parser, a malware scanner and an embedding model, all open source and self-hostable (ADR 0006).

Licences below were read from each project's repository, or the model's Hugging Face card, on 2026-11-16.

## Decision

### 1. How agents use memory and knowledge: platform actions, not new node types

Memory and knowledge are exposed as **built-in actions of a `platform` connector** in the catalog, used through ordinary `connector` nodes:

| Action | Reads or writes | Needs |
| --- | --- | --- |
| `platform.knowledge.search` | read | `knowledge` configured, `permissions.knowledge: read` |
| `platform.memory.read` | read | `memory` configured, `permissions.memory: read` or `read_write` |
| `platform.memory.write` | write | `permissions.memory: read_write`; the category must be in `memory.categories` |

```yaml
- id: find_policy
  type: connector
  connector: platform
  action: knowledge.search
  input:
    query: { ref: input.question }
    top_k: { const: 5 }
  output_schema: { ... }   # from the catalog entry
```

**Why not new node types:** a connector node already gets everything these calls need:
- declared actions and least-privilege permissions;
- budgets and reservations;
- timeouts and retries;
- approval rules;
- traces and validation.

New node types would duplicate all of that. The validator gains rules tying these actions to the `memory`, `knowledge` and `permissions` sections.

- **They run in the platform, not the connector runtime.** The worker executes them as an activity against the platform database, inside the run's tenant transaction (ADR 0007).
- **Memory writes are exactly-once:** the write carries its operation ID (#56), and a unique constraint in the same transaction makes retries harmless. No separate journal entry is needed.
- **Retrieved content is data, never instructions** (§17). It arrives as fields in the node's output and reaches a model only through an input mapping, which is kept apart from `instructions` (see the design choices in [`packages/agent-spec`](../../packages/agent-spec/README.md#design-choices-not-covered-by-an-adr)).

### 2. Parsing: Apache Tika server, isolated

| Option | Licence | Verdict |
| --- | --- | --- |
| **Apache Tika server** | Apache-2.0 | **Default.** A separate service covering 1,000+ formats, mature. Parsing untrusted files happens outside our processes. |
| Docling | MIT | **Optional later** for high-fidelity layout and tables. It's heavier (ML models in-process), so we'd add it behind the same interface when a use case needs it. |
| MarkItDown | MIT | Light and good for Office → Markdown, but weaker on PDFs. Possible as a fast path. |
| pypdf | BSD-3-Clause | Fine for simple PDFs, but one format only |
| Unstructured | Apache-2.0 | Capable, but a very large dependency tree; each dependency would need a licence check |
| PyMuPDF | **AGPL-3.0** | **Rejected:** it would be an imported library, which ADR 0006 doesn't allow under copyleft |

- **Tika runs as its own container with no network egress** and CPU, memory and time limits. A malicious document that exploits a parser is contained there.
- **Parsers sit behind one interface,** which returns text with structure (headings, paragraphs, pages).
- **Chunking is ours:** structure-aware, splitting on headings and then paragraphs, aiming for about 500 tokens with a small overlap, and versioned (`chunker-v1`).

### 3. Malware scanning: ClamAV, before parsing

- **ClamAV** (`clamd`, GPL-2.0) runs as a separate, unmodified service, which ADR 0006 allows. Ingestion streams each file to it before parsing.
- **A positive result** marks the source `failed`, with reason `malware`. The file is kept in quarantine for review and never parsed or indexed.
- **Signature updates** (`freshclam`) need access to ClamAV's mirrors. Self-hosters without internet access run a local mirror. A source whose scan can't complete stays `scanning` and is never indexed unscanned.

### 4. Embeddings: open-weight models through a standard API

- **One interface** with `embed_documents()` and `embed_query()`, speaking the **OpenAI-compatible `/v1/embeddings` API**. It works unchanged with Ollama (MIT), Hugging Face TEI (Apache-2.0), vLLM (Apache-2.0) and Infinity (MIT). Each model has a profile: its dimensions, maximum input, and query or document prefixes.
- **Local stack: Ollama.** One server that will also serve open-weight chat models for the model proxy in phase 7. **Production:** TEI or vLLM, chosen per deployment.
- **Default model: `nomic-embed-text-v1.5`** (Apache-2.0, 768 dimensions, small enough for a laptop). **`bge-m3`** (MIT, multilingual, 1,024 dimensions) is the documented alternative for non-English content. Other permissively licensed options are recorded for later: `bge-small-en-v1.5` and `multilingual-e5-large` (MIT), and `all-MiniLM-L6-v2`, `snowflake-arctic-embed-m-v2.0` and `gte-multilingual-base` (Apache-2.0).
- **Index generations** (§12): a generation is `(model, dimensions, chunker version)`. Chunks are stored per generation.
  - A new generation is built in the background beside the active one.
  - The tenant's active generation then switches in one step, and the old one is kept until it's retired, so **rollback is a pointer flip**.

### 5. Retrieval: hybrid, filtered twice

- **Vector:** pgvector HNSW with cosine distance, and `hnsw.iterative_scan = relaxed_order`. Without it, a filtered approximate search can return too few rows, because filters apply after the index scan (pgvector ≥ 0.8.0; the stack runs 0.8.7).
- **Keyword:** PostgreSQL full-text search, on a generated `tsvector` column queried with `websearch_to_tsquery`.
- **The two lists are merged with Reciprocal Rank Fusion** (`k = 60`), with no score calibration needed.
- **Permissions are filtered twice:**
  1. inside the query: tenant RLS (ADR 0007), plus a join on the document's ACL for the caller;
  2. in code, on the returned chunks, before they can reach a model (acceptance #28).
- **Memory and knowledge are separate domains,** with separate tables, policies and retention. Memory reads are structured (category, scope, recency) in phase 3; semantic memory search can come later.
- **Citations:** every result carries the source ID, version and chunk ID, and the run records which ones it used.

## Resolved review questions

1. **Platform actions through connector nodes.** Memory and knowledge are `platform.*` connector actions, so they reuse the existing permission, budget, approval and journaling machinery. No new node types.
2. **Default embedding model: `nomic-embed-text-v1.5`.** It's small and English-first. `bge-m3` stays the documented alternative for multilingual tenants. Index generations make switching a side-by-side rebuild.
3. **Local embedding server: Ollama**, which will also serve chat models. The platform talks only to the OpenAI-compatible `/v1/embeddings` API, so TEI or any compatible server can replace it by configuration.
4. **Default parser: Apache Tika server**, isolated from platform processes. Docling can be added later behind the same parser interface, for documents that need better table and layout handling.

## Consequences

- Specs use memory and knowledge with the permission, budget and approval machinery they already have. The catalog and validator gain the `platform` connector.
- The local stack grows by three services: Tika, ClamAV and Ollama. Each one's licence is stated in the compose inventory (ADR 0006).
- Untrusted documents are parsed and scanned outside platform processes.
- Changing the embedding model or chunker never needs a big-bang reindex: generations are built side by side and switched.
- Retrieval quality depends on the chosen model and parser. Both sit behind interfaces, so they can be upgraded per deployment.

## Amendment (2026-11-24, #219): memory and knowledge from the API and the UI

- **Memories belong to the person they're about.** `/v1/memories` and the UI's **Memory** page let a person:
  - see everything agents stored about them, pending memories included;
  - confirm a pending memory, so agents may use it;
  - correct a memory, which becomes user-sourced and active;
  - delete one memory, all of one agent's, or all of them.

  No one else sees the content, admins included. Their summary (`/v1/memories/summary`) counts memories by agent, category and status, with no content and no IDs. Another person's memory answers 404, as a missing one does.
- **Knowledge sources are managed by owners and admins:**
  - they create sources (with an optional key specs can use), upload documents, set who may read them (everyone, or named people) and delete sources;
  - everyone else sees the sources they may read, by the same rule retrieval applies;
  - a source a person may not read answers 404.
- **Uploads go to object storage** under the tenant's prefix, in the deployment's own S3 bucket. A short list of document types is allowed (PDF, Word, ODT, RTF, text, Markdown, HTML, CSV), and size is capped. The existing ingestion workflow then runs on the workers: ClamAV, Tika, chunking, embedding. The worker process now runs ingestion whenever `TIKA_URL`, `CLAMAV_ADDR` and object storage are set.
- **Deleting a source** marks it `deleting`, so retrieval stops serving it in the same request. A `KnowledgeSourceDeletion` workflow then removes its files, versions, chunks and vectors.

## Amendment (2026-11-24, #220): recalling memories by meaning

`platform.memory.read` takes an optional `query`. With it, memories come back closest in meaning first, each with its `similarity`. Without it, they come back newest first, as before.
- **Filtered, then ranked.** The read applies the same filters first: this person, this agent, permitted categories, active, unexpired, newest 200. It then ranks that set exactly by cosine similarity. No approximate index is needed: one person's memories with one agent are a small set.
- **One vector per memory and model,** in `memory_embeddings` (migration 0025). Each records the SHA-256 of the text it was made from.
  - A write stores its vector in the same transaction, when the embedding server is up.
  - A correction (from the API, which can't embed) leaves a vector that no longer matches, so it's ignored.
  - Anything missing or stale is embedded at the next recall, before ranking. A new embedding model fills in the same way, with no rebuild.
- **Without an embedding server,** recall falls back to newest first and says so (`by_meaning: false`), as knowledge search does with `keyword_only`.
- **Deleting a memory deletes its vectors** (`ON DELETE CASCADE`), so user and tenant deletion need nothing new.
