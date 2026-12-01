# Zerolag Level 4, plan 1 — knowledge core, ontology and quality harness — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** a working, measured knowledge core. It ingests complex documents, answers with page
citations under a per-agent document scope, and has an ontology system and a provenance graph,
plus a harness that says with numbers how good it is. There is no UI: a CLI only.

**Architecture:** two new uv workspace packages, kept separate per the spec.
- `services/ontology` (`zerolag_ontology`): the format, the base ontology, import, versions and
  coverage.
- `services/knowledge` (`zerolag_knowledge`): ingest, the text baseline, the graph, retrieval and
  answering.

Both use Postgres with pgvector, in their own schema (`knowledge`) of a database given by URL.
Models are reached only through Zerolag's gateway with a `dev` token; embeddings and reranking run
locally with fastembed. The harness (`zerolag_knowledge.evals`) scores everything against two
corpora.

**Tech Stack:** Python 3.12, SQLAlchemy async + asyncpg, pgvector (Python package `pgvector`),
Docling, pypdf, fastembed, SciPy, NetworkX, RDFLib, Pydantic, httpx, pytest.

**Spec:** `docs/superpowers/specs/2026-12-01-zerolag-level4-design.md` (§6.2–6.8, §6.5a, §7 plan 1
order, §7a pass bars, §10).

## Global Constraints

- **Dependencies:** OSI licences only. Check each one before adding it, and record it in the
  package's README.
  - Docling: MIT. pypdf: BSD. fastembed: Apache-2.0. pgvector: PostgreSQL licence.
  - RDFLib: BSD. SciPy and NetworkX: BSD.
  - The embedding model `nomic-ai/nomic-embed-text-v1.5`: Apache-2.0, 768 dimensions.
  - The reranker default is `BAAI/bge-reranker-base` (MIT), via fastembed's text cross-encoder.
    Confirm both are in fastembed's supported list.
  - **Reuse before writing** (user, 2026-12-01):
    - Docling's `HybridChunker` (MIT) for chunking;
    - LightRAG's (MIT) entity/relation extraction prompt as the starting point for ours;
    - RapidFuzz (MIT) for name matching;
    - HippoRAG 2's (MIT) Personalised PageRank retrieval step, adapted.

    Copied or adapted code keeps its MIT notice and is credited in the package README.
  - **Never:** ParadeDB/pg_search (AGPL), FalkorDB (SSPL), Memgraph (BSL), Neo4j (GPL).
- **English only:** the `english` text-search configuration.
- **LLMs only through Zerolag's gateway:**
  - Settings `ZEROLAG_KNOWLEDGE_GATEWAY_URL` (default `http://localhost:8000/gateway`) and
    `ZEROLAG_KNOWLEDGE_GATEWAY_TOKEN` (a `dev` token).
  - Model ids are `provider/name` from `config/models.yaml`.
  - Unit tests use a fake LLM. Real calls only run under `ZEROLAG_LIVE=1`.
- **Document text is untrusted data** in every prompt: extraction, drafting and answering. Wrap it
  the way `tools.UNTRUSTED` does in the agent templates.
- **Provenance on everything** (spec §6.5a):
  - every chunk has a document and a citation unit;
  - every entity mention, fact source and attribute value has a chunk and a document.
- **Citation units:**
  - PDF and image: `page`.
  - DOCX, HTML and Markdown: `section` (the heading path).
  - XLSX and CSV: `sheet` + `row`.
- **Scope:** a `Scope` is an immutable set of document ids plus a `version` string. Every
  retrieval filters by it inside SQL. The checklist never mutates chunks, entities or facts.
- **Exact sentences:**
  - **Refusal:** `"That isn't in the knowledge I have."`
  - **Parse failure:** `"This document couldn't be read."`
  - **Low quality:** `"Some pages of this document had little readable text."`
- **Limits:**
  - 50 MB per file.
  - Chunks: about 600 tokens, aligned to headings; tables and rows are never split.
  - Answer context budget: 3,000 tokens by default, 8,000 at most.
  - At most 12 passages per question, always whole chunks (never truncated).
- **Pass bars (§7a), on corpus 1:**
  - answer accuracy ≥ 85%;
  - citation precision ≥ 90%;
  - correct refusal ≥ 90%;
  - wrong-document rate ≤ 5%.
  - **The graph is kept as the default** only if multi-hop accuracy improves by ≥ 10 points with
    lookup accuracy falling by no more than 2.
  - **Regression gate:** no metric may drop more than 2 points against the stored baseline.
- **Model spend:** about $5 in total for this plan (the bake-off, corpus grading and drafting). The
  harness stops cleanly at the gateway cap.
- **Postgres:** the dev stack uses `pgvector/pgvector:pg17` (an OSS image, the same major version)
  instead of `postgres:17`. Tests use the database `zerolag_knowledge_test`.
- **Work:** on branch `feat/l4-core` in `.worktrees/l4-core`. Commits are Conventional, ending
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A switched-off document must leave no trace in an answer.** Its chunks, its single-source facts
   and its attribute values are invisible, and a fact that has another switched-on source remains,
   cited only to that source. Pinned in Tasks 4 and 8.
2. **A question nothing answers.** The answer is exactly the refusal sentence, never a guess. Pinned
   in Tasks 5 and 6.
3. **A table split across pages, or a price only inside a table.** The answer cites the right page
   and value. Pinned in Tasks 3 and 6 (corpus 1 includes it).
4. **Two different entities with near-identical names** ("Skyline Heights" Pune vs "Skyline Heights"
   Mumbai). They are not merged. Pinned in Task 8 (corpus 1 includes the pair).
5. **A re-uploaded or changed document.** The same hash is deduped; a changed file replaces the old
   version's chunks and provenance, with no stale facts left behind. Pinned in Tasks 3 and 8.

---

### Task 1: Packages, database and scopes

**Files:**
- Create: `services/ontology/` and `services/knowledge/` (each with `pyproject.toml`,
  `README.md` listing licences, `src/`-less package dir `zerolag_ontology/` / `zerolag_knowledge/`,
  and `tests/`).
- Create: `zerolag_knowledge/config.py`, `db.py` (the async engine and `create_schema()`),
  `models.py`, `scope.py`.
- Modify: root `pyproject.toml` (workspace members already glob `services/*`; add the dev deps),
  `docker-compose.yml` (Postgres image), `scripts/check` (run the two packages' tests), and
  `deploy/postgres/init.sql` (`CREATE DATABASE zerolag_knowledge_test;` and
  `CREATE EXTENSION IF NOT EXISTS vector` in each knowledge database at schema creation).

**Interfaces:**
- **Produces:**
  - `KnowledgeSettings` (pydantic-settings, prefix `ZEROLAG_KNOWLEDGE_`): `database_url`,
    `gateway_url`, `gateway_token`, `embed_model`, `rerank_model`, `context_tokens=3000`.
  - `async create_schema(engine)`: creates the `knowledge` schema, the extension and all tables.
    It is idempotent.
  - **Tables (SQLAlchemy models):**
    - `KnowledgeBase(id, account_id, name, level: "company"|"agent", agent_id|None)`.
    - `Document(id, kb_id, title, filename, mime, sha256, size, status: queued|parsing|indexed|failed, error, quality: ok|low, version, superseded_by|None, created_at)`.
    - `Chunk(id, document_id, kb_id, ordinal, text, header, unit_kind: page|section|sheet_row, unit_label, page|None, tokens, tsv: TSVECTOR generated from header||text, embedding: VECTOR(768))`.
      Indexes: GIN on tsv, HNSW cosine on embedding, btree on document_id.
  - `Scope(document_ids: frozenset[str], version: str)`, with
    `Scope.of(ids) -> Scope`, where `version` is the sha1 of the sorted ids.

- [ ] **Step 1: Write the failing tests.**
  - `test_create_schema_is_idempotent`
  - `test_vector_extension_available`
  - `test_scope_version_is_stable_and_order_independent`
  - `test_chunk_tsv_generated` (an insert yields a tsv with English stems)
  - `test_hnsw_and_gin_indexes_exist`

  Use a pytest fixture `kdb` that creates a fresh schema in `zerolag_knowledge_test` and drops it
  afterwards.
- [ ] **Step 2: Run them and check they fail.** Run:
  `cd services/knowledge && uv run pytest -q`.
- [ ] **Step 3: Implement.** Switch the compose image to `pgvector/pgvector:pg17`. In
  `scripts/check`, add `step "knowledge tests"` and `step "ontology tests"`.
- [ ] **Step 4: Run them and check they pass.** Then run `scripts/check py`.
- [ ] **Step 5: Commit** with `feat(knowledge): packages, schema and scopes`.

### Task 2: Corpus 1, a synthetic company with an exact answer key

**Files:**
- Create: `services/knowledge/zerolag_knowledge/evals/corpus1/`:
  - `world.yaml`: the ground truth.
  - `render.py`: renders the world into documents.
  - `questions.py`: generates the questions from the world.
- Create: `services/knowledge/evals/corpus1/`: the generated documents and `answers.jsonl`.
  Both are checked in and regenerated by `python -m zerolag_knowledge.evals.corpus1`.
- Test: `services/knowledge/tests/test_corpus1.py`

**Interfaces:**
- **The world:** a fictional real-estate developer, "Corvane Developers", with:
  - 6 projects;
  - 2 near-name pairs, e.g. "Skyline Heights" in Pune and Mumbai;
  - unit types with prices;
  - amenities, locations and possession dates;
  - one price amendment with an effective date that supersedes an earlier price;
  - one deliberate unresolved contradiction between two brochures;
  - company policies;
  - people and roles.
- **Rendered documents (~20):**
  - brochure PDFs with text and tables, including a table split across pages;
  - a price list as XLSX;
  - policies as DOCX and Markdown;
  - one scanned page, rendered as a PNG image of text;
  - an HTML press release.

  Use reportlab (BSD), python-docx (MIT), openpyxl (MIT) and Pillow (HPND). Check the licences.
  Rendering is deterministic, with a fixed seed.
- **`answers.jsonl` rows:**
  `{id, type: lookup|multihop|table|superseded|contradiction|unanswerable, question, answer, accept: [strings], sources: [{file, unit_label}]}`.
  - About 100 rows, at least 15 of each type except contradiction (≥5) and unanswerable (≥15).
  - Every answer is derived from `world.yaml` by code, never typed by hand.

- [ ] **Step 1: Write the failing tests.**
  - `test_render_is_deterministic` (a second render has identical bytes or text)
  - `test_every_answer_source_exists_in_rendered_docs` (each cited unit_label appears in the parsed
    text of that file, via pypdf/openpyxl/docx readers)
  - `test_question_type_counts`
  - `test_near_name_pair_present`
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement**, then generate and commit the corpus.
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Commit** with `feat(knowledge): synthetic corpus with exact answer key`.

### Task 3: Ingest, parse and chunk (text baseline, part 1)

**Files:**
- Create: `zerolag_knowledge/ingest/` with `parse.py`, `chunk.py` and `pipeline.py`.
- Test: `tests/test_parse.py`, `tests/test_chunk.py`, `tests/test_ingest.py`

**Interfaces:**
- **`parse(path) -> ParsedDoc`**, where `ParsedDoc(blocks: list[Block], quality, pages)` and
  `Block(kind: heading|text|table|table_row, text, level, unit_kind, unit_label, page|None)`.
  - Docling is the main parser, with OCR on for images and pages that have little text.
  - pypdf is the fallback for PDFs when Docling fails.
  - XLSX/CSV become one block per row (`"Col: val | Col: val"`), with unit `sheet_row`
    (`"Sheet1!r12"`).
- **`chunk(parsed, title) -> list[ChunkDraft]`**: built on Docling's `HybridChunker`
  (configured, not rewritten); the rules below are what it must satisfy:
  - about 600 tokens (tiktoken-free: count with a whitespace/char heuristic of 4 chars per token);
  - break on heading changes;
  - tables never split, each row of a large table a unit;
  - the header is `"[{title} › {heading path}]"`.
- **`async ingest(session, kb_id, path, *, embedder) -> Document`:**
  - checks size and hash; for the same sha256 in the kb, returns the existing document;
  - for the same filename with a new hash, creates a new version and deletes the old one's chunks
    in the same transaction;
  - sets status and quality, then writes the chunks with embeddings.
- **The embedder protocol:** `Embedder.embed_docs(list[str]) -> list[list[float]]` and
  `embed_query(str) -> list[float]`.
  - `FastEmbedder` uses nomic, with the `search_document:` and `search_query:` prefixes nomic
    requires.
  - `FakeEmbedder` (tests) is a deterministic hash-to-vector.

- [ ] **Step 1: Write the failing tests** against corpus 1 files.
  - The split-page table yields one table block per page, with the right pages.
  - The scanned PNG yields OCR text containing a known phrase.
  - XLSX rows become `sheet_row` units.
  - No chunk splits a table row.
  - Headers carry the heading path.
  - Re-ingesting the same file is a no-op (the same id).
  - A changed file replaces the old chunks (Review Focus 5).
  - A file over 50 MB is refused with a sentence.
  - An unreadable file gets `status=failed` with `"This document couldn't be read."`
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.** Docling's model download happens once. Cache it under
  `~/.cache/zerolag/docling`, and mark the slow parse tests `@pytest.mark.slow` (they are included
  in `scripts/check`).
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Commit** with `feat(knowledge): ingest with structure-aware chunks and citation units`.

### Task 4: Hybrid retrieval with scope filtering (text baseline, part 2)

**Files:**
- Create: `zerolag_knowledge/retrieve/` with `hybrid.py`, `rerank.py` and `context.py`.
- Test: `tests/test_retrieve.py`

**Interfaces:**
- **`async hybrid(session, scope: Scope, query, *, embedder, k=40) -> list[Candidate]`**:
  - vector top-k (pgvector cosine with `SET LOCAL hnsw.iterative_scan = relaxed_order`) plus
    keyword top-k (`websearch_to_tsquery('english', …)`);
  - **both filtered by `chunk.document_id = ANY(:scope)` in SQL**;
  - combined by reciprocal rank fusion (k=60).
- **`Reranker.rerank(query, candidates, top=12) -> list[Candidate]`**: `FastReranker`
  (bge-reranker-base) and a `PassThroughReranker` for tests.
- **`build_context(candidates, budget_tokens) -> AnswerContext`**: whole chunks only, in rank
  order, until the budget is reached.
  - `AnswerContext(passages: list[Passage(n, doc_title, unit_label, text)], token_count)`.
  - Every passage is numbered `[n]` for citation.
- **Latency:** `hybrid` + rerank p50 ≤ 400 ms on corpus 1 with the real models (measured, not
  asserted in unit tests).

- [ ] **Step 1: Write the failing tests.**
  - An in-scope chunk is found by keyword and by meaning.
  - **A chunk whose document is out of scope is never returned, even when it is the best match**
    (Review Focus 1).
  - An empty scope returns nothing.
  - RRF ordering is correct on a constructed case.
  - The context never truncates a chunk and respects the budget.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Commit** with `feat(knowledge): scoped hybrid retrieval and rerank`.

### Task 5: Answering through the gateway, the harness and the text baseline

**Files:**
- Create:
  - `zerolag_knowledge/llm.py`: the gateway client.
  - `zerolag_knowledge/answer.py`.
  - `zerolag_knowledge/evals/harness.py` and `evals/metrics.py`.
  - `zerolag_knowledge/cli.py` (console script `zk`).
- Create: `services/knowledge/evals/BASELINE.md`.
- Test: `tests/test_answer.py`, `tests/test_metrics.py`

**Interfaces:**
- **`LLM.complete(model, system, messages, *, max_tokens, cache_system=True) -> LLMReply(text, usage, cost_usd)`**:
  - posts to `{gateway_url}/v1/messages` with the `dev` token;
  - reads `x-zerolag-cost-usd`;
  - marks the system prompt for prompt caching;
  - `FakeLLM` is used in tests.
- **`async answer(question, context, *, llm, model) -> Answer(text, citations: list[int], grounded: bool, cost_usd)`**:
  - The system prompt has the rules: answer only from the numbered passages; cite `[n]`; apply the
    supersession and contradiction rule (spec §2: newest with the earlier one mentioned, or both
    with a note that they disagree); refuse with the exact sentence when the passages don't answer.
  - The passages are wrapped as untrusted data.
  - Citations are parsed and validated (an `[n]` outside the passage list is stripped).
  - `grounded` is false when the answer is the refusal or has no valid citation.
  - When retrieval returns no candidate above the relevance floor (rerank score < `floor`, default
    from the harness), the answer is the refusal **without a model call**.
- **Metrics (`metrics.py`, pure functions):**
  - `hit_at_k`;
  - `wrong_document_rate`;
  - `answer_correct(answer, accept)` (case-insensitive contains any accept string; numbers
    normalised; an LLM grader only for multihop, via a small model, logged);
  - `citation_precision`;
  - `refusal_correct`;
  - `summarise(results) -> dict` per question type.
- **The `zk` CLI:**
  - `zk ingest <kb> <files…>`
  - `zk ask <kb> "<question>" [--docs id,id]`
  - `zk eval --corpus corpus1|corpus2 --mode text|graph [--model …] [--answer-model …]`

  `zk eval` writes `evals/results/<timestamp>.json` (git-ignored) and prints a summary table with
  cost and latency.

- [ ] **Step 1: Write the failing tests.**
  - The refusal is exact.
  - An invalid citation is stripped.
  - No model call happens below the floor.
  - Untrusted wrapping is present.
  - Each metric is checked on hand cases.
  - **Review Focus 2:** an unanswerable question produces the refusal.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Run the text baseline** (`ZEROLAG_LIVE=1`, gateway running, `dev` token): run
  `zk eval --corpus corpus1 --mode text` with the answer model `anthropic/claude-haiku-5-5`. Record
  the per-type numbers, cost and p50/p95 latency in `BASELINE.md`.
- [ ] **Step 6: Commit** with `feat(knowledge): cited answers, harness and text baseline`.

### Task 6: The ontology system

**Files:**
- Create: `services/ontology/zerolag_ontology/` with `model.py`, `base.yaml`, `load.py`
  (YAML + OWL), `versions.py`, `coverage.py` and `draft.py`.
- Test: `services/ontology/tests/`

**Interfaces:**
- **`Ontology(version, parent, entity_types: dict[str, EntityType], relation_types: dict[str, RelationType])`**:
  - `EntityType(name, description, examples, attributes, aliases, mode: annotate|strict)`.
  - `RelationType(name, source, target, description)`.
- **`base()`** returns the shared base ontology: Document, Section, Person, Organisation, Place,
  Date, Amount, Product, Event.
- **`extend(parent, additions) -> Ontology`** adds types. Redefining an existing type raises
  `OntologyError("… can't be redefined …")` (spec §6.5a).
- **`load_yaml(text)` and `load_owl(bytes) -> (Ontology, report: list[str])`**:
  - OWL classes become entity types; object properties become relations with domain and range;
    `rdfs:label` and `rdfs:comment` become descriptions.
  - Unsupported constructs (datatype properties, restrictions) are listed in `report`.
- **`OntologyStore`** (tables in the `knowledge` schema: ontology versions per account):
  `save(account_id, ontology) -> version` and `get(version)`. Saved versions are immutable.
- **`coverage(extractions, ontology) -> CoverageReport(by_type, unmatched: list[(label, count, examples)])`.**
- **`async draft(samples: list[str], *, llm, model, base) -> Ontology`**:
  - one standard-tier call;
  - the samples are wrapped as untrusted data;
  - the JSON output is validated, with types and examples drawn from the samples.

- [ ] **Step 1: Write the failing tests.**
  - The base loads.
  - `extend` refuses a redefinition.
  - YAML round-trips.
  - An OWL fixture (a small hand-written `.owl` covering Project/Developer/builds) imports with the
    right relations.
  - Unsupported constructs are reported.
  - Saved versions are immutable.
  - Coverage counts are correct on a constructed case.
  - `draft` with a FakeLLM produces a valid ontology; malformed output gives a plain error.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5:** with `ZEROLAG_LIVE=1`, draft an ontology from 3 corpus 1 documents with
  `anthropic/claude-sonnet-5-5`. Save it as `services/knowledge/evals/corpus1/ontology.yaml` after
  a human-readable check (types should cover Project, Developer, UnitType, Price, Amenity and
  Location).
- [ ] **Step 6: Commit** with `feat(ontology): format, base, YAML/OWL import, versions, coverage, drafting`.

### Task 7: Ontology-guided extraction

**Files:**
- Create: `zerolag_knowledge/graph/` with `extract.py` and `skip.py`.
- Test: `tests/test_extract.py`

**Interfaces:**
- **`async extract(chunk, ontology, *, llm, model, escalate_model) -> Extraction(mentions: list[Mention(type, name, attributes, span)], facts: list[FactDraft(relation, source_name, target_name, effective_date|None)])`**:
  - one call per chunk;
  - the prompt starts from LightRAG's extraction prompt (MIT, credited), adapted to our ontology
    types and JSON output;
  - the ontology and instructions are a cached system prefix;
  - the chunk text is wrapped as untrusted data;
  - the output is JSON, validated against the ontology (unknown types are kept as `Thing`, in
    annotate mode);
  - invalid output, or more than 30% unknown types, means one retry with `escalate_model`.
- **`should_skip(chunk) -> bool`**: repeated header/footer text across a document, table-of-contents
  patterns, near-empty chunks, and duplicates by normalised text hash.
- Per-call cost is recorded.

- [ ] **Step 1: Write the failing tests** with FakeLLM:
  - valid output parsed;
  - unknown type → `Thing`;
  - invalid JSON → escalation called once;
  - skip rules;
  - the untrusted wrapper is present;
  - the cached prefix is identical across chunks.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Commit** with `feat(knowledge): ontology-guided extraction with escalation`.

### Task 8: The account graph with provenance, entity resolution and the scoped view

**Files:**
- Create: `zerolag_knowledge/graph/` with `store.py`, `resolve.py` and `view.py`.
- Modify: `ingest/pipeline.py`, to extract and store when a knowledge base has graph mode on.
- Test: `tests/test_graph_store.py`, `tests/test_resolve.py`, `tests/test_view.py`

**Interfaces:**
- **Tables:**
  - `Entity(id, account_id, type, name, aliases[], embedding VECTOR(768))`
  - `Mention(entity_id, chunk_id, document_id, span)`
  - `Fact(id, account_id, relation, source_id, target_id, effective_date|None)`
  - `FactSource(fact_id, chunk_id, document_id)`
  - `AttrValue(entity_id, name, value, chunk_id, document_id, effective_date|None)`

  Indexes on `document_id` everywhere.
- **`async resolve(session, account_id, mention) -> entity_id`.** A merge needs all of:
  - the same type;
  - (a normalised name or alias equal, or RapidFuzz `token_set_ratio` ≥ 92) OR (name embedding cosine ≥ 0.90 AND a shared context
    signal: a shared location or attribute, or a co-mentioned entity).

  Otherwise it creates a new entity. Merges keep every mention's provenance (Review Focus 4: the
  near-name pair must stay two entities).
- **`async visible_facts(session, account_id, scope) -> set[fact_id]`**: the facts with ≥1
  `FactSource` in scope. It is cached in memory, keyed by `(account_id, scope.version)`, and
  invalidated when documents change.
- **`async delete_document(session, document_id)`**: deletes the document's chunks, mentions,
  sources and values, then garbage-collects facts and entities with no remaining sources.
- **Attribute values** are visible only when their document is in scope.

- [ ] **Step 1: Write the failing tests.**
  - The same entity from two documents is merged, with 2 mentions.
  - The near-name pair from corpus 1 is not merged.
  - **Review Focus 1:**
    - scope without doc B → B-only facts are invisible;
    - a fact sourced by A and B stays, with only A cited;
    - B's attribute values are hidden.
  - A delete garbage-collects orphans.
  - A changed document re-ingest leaves no stale facts (Review Focus 5).
  - `visible_facts` stays correct after a checklist change, because the scope version changes.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Commit** with `feat(knowledge): account graph with provenance, resolution and scoped view`.

### Task 9: Graph-ranked retrieval and the graph against the text ablation

**Files:**
- Create: `zerolag_knowledge/retrieve/` with `link.py`, `ppr.py` and `route.py`.
- Modify: `retrieve/context.py` (graph facts as passages with their sources) and `cli.py`
  (`--mode graph`).
- Test: `tests/test_ppr.py`, `tests/test_route.py`

**Interfaces:**
- **`link(session, account_id, scope, question, *, embedder) -> list[(entity_id, weight)]`**: alias,
  keyword and embedding match over visible entities. No LLM.
- **`ppr(adjacency, seeds, alpha=0.5, iters=30) -> dict[entity_id, score]`**: SciPy sparse power
  iteration over the visible-fact subgraph only, adapted from HippoRAG 2's retrieval step (MIT,
  credited), including its passage-node weighting.
- **`route(question) -> "lookup"|"multihop"`**: rules only (multiple entities linked, comparison or
  aggregation words, "which … that …"). Graph expansion runs only for `multihop`.
- **Graph mode context:**
  - hybrid candidates, plus the chunks that support the top PPR facts;
  - those facts rendered as `"Subject —relation→ Object"` passages, each with the citations of
    their in-scope sources;
  - always mixed with chunk text, within the same budget.

- [ ] **Step 1: Write the failing tests.**
  - PPR on a toy graph ranks the expected node first.
  - PPR never visits out-of-scope facts.
  - Route rules hold on example questions.
  - Graph passages cite only in-scope sources.
- [ ] **Step 2: Run them and check they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and check they pass.**
- [ ] **Step 5: Run the ablation** (`ZEROLAG_LIVE=1`): ingest corpus 1 with graph mode, using the
  Task 6 ontology and Haiku extraction. Run `zk eval --mode text` and `--mode graph` with the same
  answer model. Record both in `BASELINE.md` with a verdict against the §7a graph bar.
- [ ] **Step 6: Commit** with `feat(knowledge): graph-ranked retrieval and text-vs-graph ablation`.

### Task 10: Corpus 2, the model bake-off and the report

**Files:**
- Create: `services/knowledge/evals/corpus2/`:
  - 2–3 SEC 10-K filings as PDFs (public domain; record the source URL and filing id in
    `SOURCES.md`; keep the total under 20 MB);
  - `answers.jsonl`: about 40 questions written and checked by the implementer from the filings'
    text, with pages; types lookup, table, multihop and unanswerable.
- Modify: `BASELINE.md`.

- [ ] **Step 1:** add corpus 2 and its questions. A test checks every cited page contains the
  answer's key number or phrase.
- [ ] **Step 1b: Public benchmark slice:** add 50 questions from **MultiHop-RAG** or
  **GraphRAG-Bench**, whichever has a licence allowing this use (check and record it in
  `SOURCES.md`; if neither does, use HotpotQA, CC BY-SA 4.0). Store them as `evals/corpus3/` in the
  same `answers.jsonl` format, and run them in text and graph mode.
- [ ] **Step 2: The bake-off** (`ZEROLAG_LIVE=1`, within the ~$5 budget): on corpus 1, in graph
  mode if it won in Task 9, else text mode.
  - **Extraction:** `anthropic/claude-haiku-5-5` vs `openai/gpt-6-luna`. Score extraction
    precision/recall against `world.yaml`, invalid-output rate and cost.
  - **Answering:** Haiku 5.5, GPT-6 Luna, GPT-6.1 Terra, Sonnet 5.5 and GPT-6.2 Sol, run on a fixed
    retrieval. Score accuracy, citation precision, refusal correctness, cost and latency.
  - **Contextual line ablation:** on and off.
  - **Experiments only (not defaults unless they win):** GLiNER (an Apache-2.0 model, licence
    checked per model) as a free first-pass entity spotter that cuts LLM extraction calls; RAGAS
    (Apache-2.0) faithfulness scores via the gateway, compared with our metrics.
  - **Corpus 2:** the chosen defaults, run once.
- [ ] **Step 3:** write `BASELINE.md`:
  - every number;
  - the pass/fail against each §7a bar;
  - the chosen per-stage defaults (written to `KnowledgeSettings` defaults);
  - the graph verdict;
  - open risks, including the entity-merge error rate.
- [ ] **Step 4:** `scripts/check` passes.
- [ ] **Step 5: Commit** with `feat(knowledge): SEC corpus, model bake-off and baseline report`.
