# Zerolag Level 4 — Knowledge (design)

Date: 2026-12-01
Status: approved by the user 2026-12-01
Builds on: Levels 1–3 (on `main`); capability levels `docs/agent-builder-capability-levels.md`
(Level 4 = "Knowledge agent (RAG)").

## 1. Intent

Agents answer from the user's own documents, accurately, with page-level citations. Knowledge
exists at **two levels from day 1**:
- **Agent knowledge:** documents added to one agent.
- **Company knowledge:** knowledge bases owned by the account and shared by any agent connected to
  them.

The user's words (2026-12-01):
- "knowledge layer is very critical so take it very seriously";
- "assume high complexity when it comes to documents", and graph-based storage from day 1 "for
  accuracy";
- many documents per knowledge base;
- "a checklist to enable or disable" documents, "to test properly";
- a company knowledge UI "consistent with the current UI";
- an ontology that is **developed and evolved from the uploaded knowledge**, and that can also be
  **uploaded** "so that correct understanding can be established";
- the knowledge engine and the ontology system kept **separate**;
- **low cost, high accuracy, low latency**;
- build the core **fast** so real quality validation starts early, with test documents we create or
  find.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Two levels:** company and agent knowledge. An agent uses its own documents plus the company
  knowledge bases it is connected to.
- **Documents:** many per knowledge base: PDF (text and scanned), DOCX, XLSX/CSV, Markdown/HTML/TXT,
  and images (OCR).
- **The checklist:** a per-agent on/off for every document and every connected company knowledge
  base. It applies on the next question, with no rebuild.
- **Graph-based knowledge from day 1:**
  - typed entities and relationships, extracted under an ontology;
  - always alongside the original text, plus vector and keyword search.
- **Provenance-first:** every chunk, entity mention and relationship records its document, page and
  span. Switching a document off removes exactly its contribution, and every answer cites pages.
- **Ontology system (separate):**
  - draft an ontology from samples;
  - upload one (YAML or OWL/RDF);
  - version it;
  - measure coverage on the documents;
  - suggest additions from new documents (never auto-applied).
- **English only for now** (user, 2026-12-01): nomic-embed-text-v1.5, English OCR, and the
  `english` text-search configuration. Adding languages later needs a re-index.
- **Conflicting documents (my call, not yet confirmed by the user):**
  - When one document supersedes another (an effective date in the text, else the upload date), the
    answer gives the newest value and mentions the earlier one, both cited.
  - When there is no clear winner, it shows both values with their sources and says they disagree.
  - Facts carry an optional effective date.
- **Low cost, high accuracy, low latency** (§6.6), measured by a built-in evaluation harness (§6.8).
- **Studio:**
  - a company **Knowledge** area, consistent with the current UI;
  - the agent **Knowledge** tab, which replaces its "later level" placeholder;
  - an ontology viewer/editor;
  - the checklist.
- **The builder:**
  - plans knowledge agents (which knowledge, which ontology);
  - writes test cases that check answers and citations against the documents.

**Non-goals (Level 4)**
- Sign-in connectors that sync from Drive, Notion and the like: Level 5.
- Per-person access control inside a company (team and role permissions on knowledge bases): later.
  The account owner owns everything.
- Long-term memory of conversations: Level 6.
- Editing documents inside Zerolag.

**Anti-goals**
- Answers that sound right but aren't backed by a cited, switched-on document.
- A switched-off document still influencing answers through merged graph facts.
- An ontology that silently drops content: strict mode is never the default.
- Per-question costs that grow with the corpus (no 100k-token contexts).
- Any non-OSI dependency (FalkorDB/SSPL, Memgraph/BSL, hosted embedding APIs, and so on).

## 3. Constraints

- **Dependencies:** open-source, self-hostable only, with licences checked.
  - Docling: MIT.
  - pgvector: the PostgreSQL licence.
  - The embedding model (`nomic-embed-text-v1.5`): Apache-2.0, run via fastembed/ONNX (Apache-2.0).
  - The reranker: a small open-source cross-encoder, with its licence checked when it is chosen.
- **Models:** LLMs only through Zerolag's gateway (metered, daily cap). Embeddings and reranking
  run locally, because Anthropic has no embedding model.
- **Standalone agents still work:** a downloaded agent gets a snapshot of its switched-on knowledge
  (§6.7).
- **Untrusted content:** document content is untrusted data, never instructions, in every prompt.
  This covers extraction, ontology drafting and answering.
- Plain-sentence errors.

## 4. Research summary (2026-12-01)

- **Projects surveyed:** about 17 ontology/graph-RAG projects.
- **No single open-source project fits every requirement:**
  - **LightRAG** (MIT, 41k stars) has no per-document on/off filter, no two-level scope, only soft
    ontology support, and large query contexts.
  - **Cognee** (Apache-2.0) has the best OWL support, but its Kuzu store is archived and its Postgres
    graph is a demo.
  - **HippoRAG 2** (MIT) has the best accuracy for the cost (query prompts of about 1k tokens), but it
    is research code.
- **Graph stores:**
  - FalkorDB (SSPL) and Memgraph (BSL) fail the licence rule.
  - Kuzu was archived in October 2025.
  - Apache AGE needs a custom Postgres image.
- **Evidence:**
  - Graph retrieval wins on multi-hop and summary questions, and ties on simple lookups. A hybrid of
    graph and text is best.
  - An ontology improves consistency, but an ontology graph *without chunk text* collapsed to
    15–20%, so the original text must always stay in retrieval.
  - A strict ontology drops uncovered facts.
- **Ideas borrowed:**
  - **knowledgeWiki:** structure-aware chunking with tables kept whole, OCR fallback, a quality flag,
    hash dedupe, a strict refusal sentence, citation validation, and a wrong-document eval metric.
  - **imo:** limits enforced in code, a per-agent relevance floor, an explicit "found nothing", a
    grounded flag on every answer, and the truncated-chunk lesson.
  - **OpenCompany:** the SQL/FTS store as the source of truth with rebuildable projections, and the
    embedding model treated as part of the index identity.

## 5. Approaches considered

**Where knowledge lives**
- **A. One knowledge service in Zerolag (chosen; user, 2026-12-01: "think properly to support agent
  level knowledge and company level knowledge from day 1").**
  - Company and agent knowledge sit in Zerolag's Postgres.
  - Deployed agents query `/knowledge` (metered, like `/gateway` and `/tools`) with their checklist
    applied.
  - A document is processed once, and on/off changes are instant.
  - Downloads get a snapshot.
- **B. Every agent holds its own copy.** Rejected:
  - company documents would be processed again for every agent;
  - a change would have to be pushed to every container;
  - the checklist would need a redeploy.

**The engine**
- **Our own provenance-first engine (chosen).**
  - It uses HippoRAG 2-style graph-ranked retrieval, hybrid with vector and keyword search and chunk
    text.
  - Its extraction is guided by an ontology.
  - It is the only option that gives exact per-document on/off and two-level scope.
- **LightRAG as the engine.** Rejected:
  - no document filter or scopes;
  - large query contexts;
  - soft ontology support only.

  Kept as a source of ideas.
- **Cognee.** Rejected: open-core storage and an archived Kuzu. Its ontology ideas (OWL import,
  annotate and strict modes) are adopted.

**Separation (user, 2026-12-01):** the **ontology system** and the **knowledge engine** are separate
components with a narrow contract (§6.2).

## 6. Decisions

### 6.1 Components

- **`zerolag_knowledge` (engine):** a Python package inside `services/`, with no FastAPI
  dependency in its core.
  - **ingest:** parse, chunk, extract, resolve, index.
  - **retrieve.**
  - **answer context.**
  - **snapshot export/import.**
- **`zerolag_ontology` (ontology system):** a separate package.
  - **model and validation;**
  - **draft from samples;**
  - **import YAML/OWL;**
  - **versions;**
  - **coverage;**
  - **suggestions.**
- **Zerolag service:** API routes, background ingest jobs, and the `/knowledge` endpoint for agents.
- **Agent templates:** a `knowledge` tool, the same for `chat`, `io` and `task`. It calls `/knowledge`
  when deployed by Zerolag, and the vendored engine on the snapshot when standalone.

### 6.2 The ontology system

- **The ontology format** is YAML, owned by Zerolag:
  - entity types (name, description, examples, attributes, aliases);
  - relationship types (name, from-type, to-type, description);
  - a version and a parent version.
- **The base ontology** is shared by all: Document, Section, Person, Organisation, Place, Date,
  Amount, Product, Event. Topic ontologies extend it.
- **Sources of an ontology:**
  1. **Drafted from samples:** a standard-tier model reads a few pages from 2–5 documents and
     proposes types and relationships, with examples taken from the text.
  2. **Uploaded:** YAML, or OWL/RDF (classes become entity types, object properties become
     relationships, labels and comments become descriptions; via RDFLib, BSD). Unsupported OWL
     constructs are reported, not silently ignored.
  3. **Edited** in Studio.
- **Scope:** a company knowledge base has its own ontology. An agent's knowledge has an ontology too,
  and it can extend the company ontologies it connects to.
- **Versions:** every change is a new version. The engine records which version extracted each chunk.
  Changing the version re-extracts only the chunks whose types changed.
- **Coverage:** the share of extracted mentions that map to an ontology type, per type and per
  document. It is shown in Studio.
- **Suggestions:** concepts that recur but match no type, and relationships between known types that
  the schema doesn't have. Each is shown with its count and examples, and accepted or rejected by the
  person. Nothing is ever auto-applied.
- **Modes, per type:**
  - **annotate (default):** off-ontology facts are kept as generic entities;
  - **strict:** off-type facts are dropped. It is allowed only once coverage for that type is at
    least 90%.
- **Contract to the engine:** `OntologyVersion` (an immutable id plus the resolved type and
  relationship tables) and `coverage(report)`. The engine never edits ontologies.

### 6.3 The knowledge engine: ingest

1. **Accept.** Size cap 50 MB per file. The SHA-256 hash dedupes within a knowledge base, and a
   re-upload replaces the old version cleanly.
2. **Parse.**
   - Docling, structure-aware, with OCR for scanned pages and images, tables as tables, and page
     numbers plus bounding spans.
   - pypdf is the fallback.
   - A per-page quality flag marks pages with little text.
3. **Chunk.**
   - About 600 tokens, aligned to headings.
   - Tables and rows are never split.
   - Each chunk gets a `[Document › Section]` header.
   - Optional contextual line (§6.6).
4. **Extract.**
   - One small-tier model call per chunk through the gateway.
   - The ontology version and instructions form a cached prefix.
   - JSON output is validated against the ontology.
   - On invalid output or a low-confidence chunk, the chunk is escalated once to a standard-tier
     model.
   - Junk chunks are skipped: repeated headers and footers, tables of contents, near-empty or
     duplicate chunks.
5. **Resolve entities.** Alias table, embedding similarity, and a type check that merges "ABC
   Builders" and "ABC Builders Pvt Ltd". Merges keep every mention's provenance.
6. **Index.**
   - Chunks: `tsvector` plus pgvector (nomic-embed, locally).
   - Entities and relationships: plain tables with provenance arrays.
   - Graph neighbourhoods are precomputed for ranking.
7. **Status.** Each document shows its stage: queued, parsing, extracting, indexed, or failed with a
   sentence. Ingest runs in the background.

### 6.4 The knowledge engine: retrieval and answering

- **Scope:** for an agent, the scope is its switched-on documents plus its connected, switched-on
  company knowledge bases. The scope is computed once per query and applied **inside** every search.
- **Linking the question:** local embeddings, keyword search and ontology aliases map the question
  to entities and chunks. No LLM is used.
- **Candidates:**
  - vector top-k plus keyword top-k, combined by reciprocal rank fusion;
  - for multi-hop or summary questions, a graph-ranked walk (Personalised PageRank, HippoRAG 2-style)
    from the linked entities;
  - every graph fact is restricted to provenance inside the scope.
- **Rerank** locally (a small open-source cross-encoder).
- **Context:** a token budget of about 3k by default and at most 8k. It holds cited chunks and graph
  facts, always including chunk text.
- **Answer:**
  - one model call: small tier for lookups, standard tier for multi-hop questions;
  - answers only from the cited sources;
  - citations are `[doc · page]`, validated, and invalid ones are removed;
  - below the per-agent relevance floor the answer is the exact refusal "That isn't in the knowledge
    I have." (and the turn is logged as ungrounded).
- **Limits in code:** passages per question, characters per passage (whole chunks — the
  truncation lesson), and questions per minute.

### 6.5a One graph per account, and how the checklist filters it (user, 2026-12-01)

**One account-wide graph** (user, 2026-12-01: "graph per account"):
- Entities and facts from every knowledge base (company and agent) live in one graph, with entities
  merged across documents and knowledge bases. This gives the strongest cross-knowledge-base
  multi-hop reasoning.
- **Provenance tables:**
  - `mentions(entity, chunk, document)`;
  - `fact_sources(fact, chunk, document)`;
  - attribute values with their source chunk.

  A fact found in three documents has three sources.
- **The checklist never touches the graph** (user asked: "without much processing"). An agent's
  scope is a versioned set of document ids. At query time:
  - a chunk is visible if its document is in scope;
  - a fact is visible if at least one of its sources is in scope;
  - an entity is visible if at least one of its mentions is in scope;
  - an attribute value is visible if its source is in scope;
  - citations may only point at in-scope pages.

  Switching a document on or off is a metadata change, with no re-extraction or re-indexing.
  Merges decided while a document was on persist after it is switched off; text from it never
  reaches answers, but it may still shape which facts are joined (ruling, accepted).
- **Speed:**
  - source tables are indexed by document;
  - vector and keyword search filter in-database (pgvector ≥0.8 with `iterative_scan = relaxed_order`);
  - when an agent's scope version changes, its visible-fact set is materialised once and cached until
    the next change, and graph-ranked retrieval walks only that subgraph.
- **No global LLM-written entity summaries** (they would leak switched-off documents). Entity
  descriptions are assembled from in-scope mentions on demand.
- **Delete:** removing a document deletes its provenance rows; facts and entities left with no
  sources are garbage-collected. Nothing else is re-processed.
- **One account ontology**, to keep types consistent across one graph. It is the base types plus the
  company's types. Knowledge bases and agents may add types (versioned) but cannot redefine existing
  ones.

### 6.5 Agent and company scopes, and the checklist

- **Company knowledge bases:** owned by the account, each with its own documents and ontology.
- **Agent knowledge:** one per agent, with its own documents.
- **An agent's knowledge settings:**
  - the connected company knowledge bases;
  - a per-document on/off (for its own and connected documents);
  - a per-knowledge-base on/off.

  They are stored in Zerolag, apply on the next query, and are versioned so test runs record exactly
  which documents were on.
- **Removing a document** from a company knowledge base takes it out of every agent's scope.

### 6.6 Cost, latency and accuracy rules

- **Models are configurable per stage:** ontology drafting, extraction, escalation, answer-lookup and
  answer-multihop. The defaults come from the bake-off (§6.8).
- **Ingest cost:** about $0.00025 per chunk with a small model and a cached prefix (about $0.04 per
  100 pages). Embeddings and reranking cost nothing.
- **Optional contextual line per chunk:** a small model writes it at ingest. It costs about +$0.00015
  per chunk, and it is enabled per knowledge base after the bake-off proves its gain.
- **Query:** no LLM before the answer. The answer costs about $0.0005 (small tier) or $0.01
  (standard tier).
- **Caches:**
  - query embeddings;
  - retrieval results, keyed by query, scope version and ontology version;
  - prompt caching for the system prompt.
- **Latency targets:** retrieval p50 ≤ 400 ms; first answer token ≈ 1 s (streamed).

### 6.7 Standalone agents (snapshots)

- **What a download includes:** a knowledge snapshot holding the switched-on documents' chunks,
  embeddings, entities, relationships, provenance and ontology version. A Postgres+pgvector container
  is added to its `docker-compose.yml`.
- **The vendored engine** answers locally, with the same retrieval code.
- **Updates:** the snapshot is static. Re-download it, or point the agent at Zerolag, to get updates.

### 6.8 Evaluation harness and test corpora (built first)

- **Corpus 1 — synthetic, exact answer key.** We generate a fictional company's document set of
  about 20 documents:
  - brochures, price lists as tables, an amendment that supersedes earlier prices, policies, a
    scanned page and an XLSX sheet;
  - deliberate contradictions and multi-hop facts.

  The generator also writes the ground truth: entities, relationships, about 100 questions (lookup,
  multi-hop, table, temporal/superseded, and unanswerable), each with answers and pages. It is
  checked in.
- **Corpus 2 — real public documents.** A few SEC 10-K filings (public domain; dense tables and
  cross-references) with about 40 hand-checked questions. The licence status is recorded per document.
- **Metrics:**
  - retrieval hit rate@k;
  - wrong-document rate;
  - answer accuracy (exact or rubric);
  - citation precision;
  - correct refusal rate on unanswerable questions;
  - extraction precision and recall against the answer key (corpus 1);
  - ontology coverage;
  - cost per document and per question;
  - p50 and p95 retrieval latency.
- **Model bake-off:** extraction and answering run with each enabled model (Haiku 5.5, GPT-6 Luna,
  GPT-6.1 Terra, Sonnet 5.5, GPT-6.2 Sol). The results set the per-stage defaults. Budget: under
  about $5.
- **Ablations:** text-only hybrid against graph-hybrid, with and without the contextual line, and
  annotate against strict.
- **Regression gate:** the harness runs on every engine or ontology change, against a stored
  baseline.

### 6.9 Builder and Studio

- **Builder:**
  - knowledge agents (any template) get a plan section "Knowledge": which company knowledge bases,
    the agent's own documents, and the ontology (drafted, uploaded or company);
  - build test cases include answer-and-citation checks against the switched-on documents.
- **Studio**, following the existing design system:
  - **Company › Knowledge:** a list of knowledge bases → a knowledge base page with documents
    (upload many, status, quality flag, delete), an **Ontology** tab (view, edit, upload,
    coverage, suggestions, versions) and a **Try it** search.
  - **Agent › Knowledge tab:** the agent's own documents; the connected company knowledge bases; the
    checklist (switches per document and per knowledge base); and a **Test with these documents**
    link into the Test tab.

## 7. Steps (one plan each; quality first)

| Plan | Delivers |
|---|---|
| **1. Core engine + ontology + eval harness** | In this order (user approved 2026-12-01): (a) the eval harness and test corpora; (b) the **text-only baseline**: Docling ingest, structure-aware chunks, hybrid vector+keyword search, reranker, page citations, scope filtering; measured; (c) `zerolag_ontology` (format, base ontology, YAML/OWL import, draft from samples, versions, coverage); (d) the **graph layer**: ontology-guided extraction, the account graph with provenance, entity resolution, graph-ranked retrieval; measured against (b) on the same questions; (e) the model bake-off. The graph becomes the default only if it clears the §7a bar. A CLI only, with no UI. |
| **2. Knowledge service in Zerolag** | Company and agent scopes, the checklist, background ingest jobs, the `/knowledge` endpoint (metered), ontology suggestions, the API for Studio |
| **3. Builder and agents** | Plan "Knowledge" section, the `knowledge` tool in all templates, build test cases with citations, snapshot export for downloads |
| **4. Studio** | Company Knowledge area, agent Knowledge tab with the checklist, ontology editor, upload flows |

## 7a. Calls settled after the builder check (Claude's calls, 2026-12-01)

- **Scale target:** up to about 2,000 pages per knowledge base and about 10,000 per account, on a
  CPU-only 4-core machine. The latency targets assume this.
- **Model access in Plan 1:** the CLI calls models through the running Zerolag gateway with a `dev`
  token, so spend is metered. The ~$5 budget covers the bake-off, corpus 1 generation and
  LLM-graded answers. The harness stops cleanly at the cap.
- **SEC questions:** built and checked by the builder from the filings' text, with page citations.
  The user spot-checks them.
- **Citation unit by format:**
  - PDF and image: page;
  - DOCX, HTML and Markdown: section heading path;
  - XLSX/CSV: sheet and row.
- **Plan 1 pass bars (corpus 1):**
  - answer accuracy ≥ 85%;
  - citation precision ≥ 90%;
  - correct refusal on unanswerable ≥ 90%;
  - wrong-document rate ≤ 5%.
- **The graph stays** only if graph-hybrid beats text-only hybrid by ≥ 10 points on multi-hop
  questions without lowering lookup accuracy by more than 2 points.
- **Regression gate:** no metric drops more than 2 points against the stored baseline.

## 8. Left to the builder

- Exact table schemas and indexes.
- The chunk-size and PPR parameters within §6.3–6.4, tuned by the harness.
- The reranker model choice (OSI licence, CPU-friendly; chosen by the harness).
- The synthetic corpus's fictional domain and document templates.
- The question-type classifier (rules or embeddings; no LLM).

## 9. Risks

- **Extraction quality on complex layouts.** Mitigated by Docling, escalation and measured coverage.
- **Entity-resolution errors** merging distinct things. Mitigated by type checks, provenance kept on
  merges, and an unmerge in a later plan.
- **CPU cost of Docling OCR and embeddings** in the service. Mitigated by background jobs and
  measured throughput.
- **Ontology drift.** Mitigated by versions, suggestions instead of auto-changes, and the regression
  gate.
- **Snapshot size for large corpora.** Downloads warn above a size threshold.

## 10. Confidence (shared with the user, 2026-12-01)

**Overall:** about 85% that cited, accurate answers with a working checklist are achievable (the
text-hybrid foundation). About 60% that the graph adds the hoped-for ≥10 points on multi-hop
questions; plan 1 measures this before anything depends on it.

| Part | Confidence | Note |
|---|---|---|
| Provenance and checklist | ~90% | |
| Text hybrid retrieval | ~90% | |
| Parsing | ~80% | |
| Ontology system | ~80% | |
| Graph-ranked retrieval | ~60% | gain unproven on the user's documents |
| Account-wide entity resolution | ~65% | the hardest part; conservative merges, measured |
| Cost and latency targets | ~85% | |

**What raises it most:** 5–10 of the user's real documents in the test set.
