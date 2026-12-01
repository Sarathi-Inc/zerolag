# Zerolag Level 4, plan 2 — reach the quality bar, then the knowledge service — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** first lift the knowledge core to the user's quality bars with gains that hold on held-out
data; then put knowledge inside Zerolag as a service:
- company and agent knowledge bases;
- the per-agent checklist;
- background ingest jobs;
- ontology management with suggestions;
- a metered `/knowledge` endpoint for agents.

**Architecture:**
- **Part A (Tasks 1–4)** improves `zerolag_knowledge` retrieval and answering. Every change is judged
  by `zk eval` on corpus 1 (development) AND corpora 2–3 (held-out) with `--compare`.
- **Part B (Tasks 5–9)** adds `services/zerolag/zerolag/knowledge/`, which wraps the two packages:
  - Alembic migration and models;
  - Studio-facing routes under `/api/knowledge`;
  - an in-process job runner (the same pattern as builds: recover on restart);
  - the agent route `POST /knowledge/{op}`, authenticated with `zlm_` tokens like `/tools`.

  Model calls made for ingest (extraction, ontology drafting) go through Zerolag's own gateway with
  a `knowledge`-purpose token, metered against the owner's daily cap.

**Tech Stack:** as plan 1, plus FastAPI, Alembic, and Starlette multipart (python-multipart,
Apache-2.0 — already a FastAPI extra; verify).

**Spec:** `docs/superpowers/specs/2026-12-01-zerolag-level4-design.md` (§6.1, §6.2, §6.5, §6.5a,
§6.6, §7 plan 2). The user decided on 2026-12-01 to "merge plan 1 and start plan 2 with a reach the
bar step". Plan 1 results and open risks: `services/knowledge/evals/BASELINE.md`.

## Global Constraints

- **Everything from plan 1's Global Constraints still holds:**
  - OSI licences only;
  - LLMs only through the gateway;
  - document text is untrusted, defanged and wrapped;
  - provenance on everything;
  - exact sentences;
  - English only.
- **Quality bars (corpus 1, default config):**
  - accuracy ≥ 85%;
  - strict citation precision ≥ 90%;
  - correct refusal ≥ 90%;
  - wrong-document ≤ 5%.
- **Held-out rule:** a Part A change is kept only if corpus 2 and corpus 3 do not regress by more
  than 2 points on any headline metric (`zk eval --compare` against
  `evals/baseline-corpus2.json` / `baseline-corpus3.json`, created in Task 1). Tuning happens on
  corpus 1 only. The settings are frozen and committed before each held-out run.
- **Latency target:** retrieval p50 ≤ 400 ms on corpus 1, measured on the dev machine. The p50 on
  corpus 2 is reported, not gated.
- **Spend:** Part A ≤ $4 in total for model calls; Part B unit tests use FakeLLM; Part B live
  smoke ≤ $0.50.
- **Service rules (CLAUDE.md):**
  - every request's writes are committed before its response is sent;
  - errors are plain sentences;
  - no keys, URLs or headers in errors;
  - Studio calls only relative `/api/*`;
  - ids via `zerolag.ids.new_id`;
  - owner scoping via `OwnerScope`.
- **Database:** knowledge tables move under Alembic (migration `0011_knowledge`) in the Zerolag
  database, in schema `knowledge`. `create_schema` stays for the package's own tests and evals only.
- **Limits:**
  - 50 MB per file and 200 documents per knowledge base;
  - at most 2 concurrent ingest jobs per account and 4 per process;
  - `/knowledge` agent calls 120/min per token;
  - results at most 12 passages.
- **Work:** on branch `feat/l4-service` in `.worktrees/l4-service`; Conventional Commits ending
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **An agent never sees a document outside its checklist.** This covers its own switched-off
   documents, documents of company KBs it isn't connected to, and other accounts' documents, through
   every agent route. Pinned in Tasks 7 and 8.
2. **An upload that fails midway** (bad file, gateway down, cap reached). The document shows `failed`
   with a sentence, the cap is respected, and nothing half-written is searchable. Pinned in Task 6.
3. **Deleting a company KB that agents are connected to.** It disappears from every agent's scope
   immediately, with no errors in their calls. Pinned in Task 7.
4. **A held-out regression hidden by a dev gain.** Pinned in every Part A task by the
   `--compare` step.
5. **Restart during ingest.** Queued and running jobs resume or fail cleanly, and never stay
   "parsing" forever. Pinned in Task 6.

---

## Part A — reach the bar

### Task 1: Held-out baselines and a per-knowledge-base relevance floor

**Files:**
- Create: `services/knowledge/zerolag_knowledge/retrieve/floor.py`.
- Create: `services/knowledge/evals/baseline-corpus2.json` and `baseline-corpus3.json`.
- Modify: `answer.py` and `config.py`.

**Interfaces:**
- **`async calibrate_floor(session, scope, *, embedder, reranker, probes: list[str]) -> float`**:
  - runs off-topic probe questions through retrieval and rerank;
  - returns the 95th percentile of their best scores (the "noise ceiling");
  - stored per knowledge base as `KnowledgeBase.relevance_floor` (new column, nullable);
  - recalibrated after each ingest batch.
- **Probes:** a fixed list of 40 generic questions shipped in `retrieve/probes.txt`, on topics
  unrelated to any corpus (weather, sports, cooking). They are chosen without looking at any corpus.
- **`answer()`** uses the knowledge base's floor when set, else the global default.

- [ ] **Step 1:** store the current default-config results for corpora 2 and 3 as baselines. Reuse
  the Task 10b results JSON files; make no new calls if they exist.
- [ ] **Step 2:** write the tests:
  - the floor is the 95th percentile;
  - recalibration runs after ingest;
  - `answer` uses the knowledge base's floor.
- [ ] **Step 3:** implement.
- [ ] **Step 4:** freeze the settings, then run corpora 1, 2 and 3 with `--compare`. Report refusal
  correctness on corpus 2's unanswerable questions (the held-out check).
- [ ] **Step 5:** commit `feat(knowledge): per-knowledge-base relevance floor from off-topic probes`.

### Task 2: Second-pass retrieval for multi-step questions

**Interfaces:**
- **`async two_pass(session, scope, question, *, embedder, reranker) -> list[Candidate]`** (no LLM):
  - first pass as today;
  - take the top 3 passages' salient terms: capitalised multi-word names and numbers-with-units
    not in the question;
  - run a second hybrid query of the question plus those terms;
  - fuse with RRF;
  - rerank.
- **Used when** `route(question) == "multihop"`, or when the first pass's top score is below
  floor + 2.

- [ ] **Steps:**
  1. Write the tests: on a constructed two-document case, the second-hop chunk is found only
     with `two_pass`, and scope is still applied in both passes.
  2. Implement.
  3. Freeze the settings.
  4. Run evals 1, 2 and 3 with `--compare`.
  5. Keep the change only if corpus 1 multihop improves and the held-out sets don't regress;
     otherwise revert and record the result.
  6. Commit `feat(knowledge): second-pass retrieval for multi-step questions` (or
     `docs(knowledge): second-pass retrieval rejected` with the numbers).

### Task 3: Dated content and table-row citations

**Interfaces:**
- **At ingest:**
  - `chunk.effective_date` (new nullable column) is set from the chunk's text by a date parser;
    it covers "effective", "w.e.f.", "with effect from", "revised on" and ISO and long dates.
  - The document's latest date becomes `document.effective_date`.
  - Use `dateparser` only if its licence (BSD-3) checks out; otherwise use our own regex set.
- **At retrieval:**
  - When two candidates from different documents share ≥ 60% of their header and term overlap
    and both carry dates, keep both, order the newer first, and tag passages "(dated YYYY-MM-DD)",
    so the answer rule (newest wins, earlier mentioned) has what it needs.
  - When the question has a price, rate or current-value intent and a dated chunk on the same
    subject exists anywhere in scope (a keyword query restricted to dated chunks), add it.
- **Table rows:**
  - A table chunk keeps a row→unit map (`row_units`, JSON) with each row's page.
  - The answer may cite `[n:r]` (passage n, row r).
  - The validator maps `[n:r]` to that row's page.
  - Strict citation precision uses the row's page.

- [ ] **Steps:**
  1. Write the tests:
     - date extraction cases;
     - an older and a newer price chunk are both present and ordered newer first;
     - a `[n:r]` citation maps to the right page;
     - an invalid row is stripped.
  2. Implement, including a migration-free column add for the package's own schema.
  3. Freeze the settings.
  4. Run evals 1, 2 and 3 with `--compare`.
  5. Keep the change or revert per the held-out rule.
  6. Commit.

### Task 4: Latency

**Interfaces:**
- Vector and keyword queries run concurrently on two connections.
- The query embedding cache is an LRU of 1024 entries.
- The reranker uses an int8/quantised ONNX model if fastembed offers one for the same model (same
  licence); otherwise the depth falls to 16.
- The embedder and reranker load once per process, guarded by a `threading.Lock` (the parked plan 1
  item).

- [ ] **Steps:**
  1. Write the tests: concurrent queries return the same candidates as sequential ones; a cache
     hit skips the embedder; the lock gives a single load under threads.
  2. Implement.
  3. Measure p50/p95 on corpora 1 and 2.
  4. Run evals 1, 2 and 3 with `--compare`, with no accuracy regression.
  5. Write the final Part A section of BASELINE.md: the bars, pass or fail, and what was kept or
     rejected.
  6. Commit.

**Part A exit:**
- If the bars pass, say so.
- If they don't, BASELINE.md states the remaining gap. The user chooses whether to continue on
  quality or proceed to Part B. The controller asks, as this is the user's call.

---

## Part B — the knowledge service

### Task 5: Service models, migration and package wiring

**Files:**
- Modify: `services/zerolag/pyproject.toml`, to depend on `zerolag-knowledge` and
  `zerolag-ontology` (workspace).
- Create: `services/zerolag/migrations/versions/0011_knowledge.py`.
- Create: `services/zerolag/zerolag/knowledge/__init__.py` and `models.py`.

**Interfaces:**
- **The migration** creates schema `knowledge`, the vector extension, and all plan 1 tables
  (generated from the package metadata at migration time is NOT allowed — write explicit
  `op.create_table`s so future changes diff cleanly).
- **New service tables in schema `knowledge`:**
  - `agent_knowledge(agent_id PK, kb_id, scope_version)`, where an agent's own knowledge base is
    created on first use;
  - `agent_connections(agent_id, kb_id, enabled)`;
  - `document_switches(agent_id, document_id, enabled)`;
  - `ingest_jobs(id, account_id, kb_id, document_id, status: queued|running|done|failed, error, cost_usd, created_at, started_at, finished_at)`;
  - `ontology_suggestions(id, account_id, kind: type|relation, label, count, examples JSON, status: open|accepted|rejected, created_at)`.
- **`KnowledgeBase.account_id`** equals the Zerolag `users.id` (the owner); `level=company|agent`.
- **`async scope_for_agent(db, agent_id) -> Scope`** returns the agent's own switched-on documents
  plus the switched-on documents of connected, enabled company knowledge bases. Documents default to
  on. The scope version changes whenever any switch, connection or document changes.

- [ ] **Steps:**
  1. Write the tests:
     - the migration upgrades and downgrades on `zerolag_test`;
     - `scope_for_agent` covers defaults, switching off one document, disconnecting a knowledge
       base, a deleted company knowledge base disappearing, and a cross-account document never
       included (Review Focus 1 and 3).
  2. Implement.
  3. Run `scripts/check py`.
  4. Commit.

### Task 6: Ingest jobs

**Files:**
- Create: `zerolag/knowledge/jobs.py`.
- Modify: `app.py`, so the lifespan starts and recovers jobs.

**Interfaces:**
- **`async enqueue(db, account_id, kb_id, upload_path, filename) -> IngestJob`**:
  - saves the file under the data dir (`settings.knowledge_dir/<account>/<kb>/<uuid>-<filename>`);
  - the job row is committed before the response.
- **The runner** is an asyncio task pool with the concurrency limits from Global Constraints:
  - it calls `zerolag_knowledge.ingest.pipeline.ingest(...)`, with `graph=kb.graph_enabled`;
  - the LLM is the Zerolag gateway client with a `knowledge`-purpose token per account, issued
    with `tokens.issue_token(…, "knowledge", …)`, so spend is metered and capped;
  - after each document it recalibrates the knowledge base's floor (Task 1) and records coverage
    "unmatched" items into `ontology_suggestions` (counts merged by label);
  - on start, `running` jobs become `queued` again, and a document stuck in parsing is reset.
- **A failure** (parse, cap reached, gateway down) gives the job `failed` with a plain sentence. The
  document is never left half-searchable (the pipeline's single-transaction store), as in Review
  Focus 2.

- [ ] **Steps:**
  1. Write the tests with FakeLLM:
     - enqueue then run gives a document indexed;
     - the cap is reached gives failed with the cap sentence;
     - a restart re-queues;
     - concurrency limits hold;
     - suggestions are recorded.
  2. Implement.
  3. Commit.

### Task 7: Studio API — knowledge bases, documents, checklist

**Files:** create `zerolag/knowledge/routes.py`, with the router under `/api/knowledge`.

**Endpoints** (all scoped to the owner; JSON; uploads multipart):
- **Knowledge bases:**
  - `GET /api/knowledge/bases`;
  - `POST /api/knowledge/bases` (`{name}`, company level);
  - `PATCH` / `DELETE /api/knowledge/bases/{id}` (rename, `graph_enabled`, delete).
- **Documents:**
  - `GET /api/knowledge/bases/{id}/documents` (status, quality, pages, cost, created);
  - `POST /api/knowledge/bases/{id}/documents` (one or many files);
  - `DELETE /api/knowledge/documents/{id}`.
- **The agent's own knowledge base:** `GET /api/knowledge/agents/{agent_id}` returns the agent's
  own knowledge base plus its documents, the connections and the switches (the full checklist).
- **Checklist:**
  - `PUT /api/knowledge/agents/{agent_id}/connections/{kb_id}` (`{enabled}`);
  - `PUT /api/knowledge/agents/{agent_id}/documents/{document_id}` (`{enabled}`);
  - `POST /api/knowledge/agents/{agent_id}/documents` (upload to the agent's own knowledge base).
- **Try it:** `POST /api/knowledge/agents/{agent_id}/search` (`{query}`) returns passages with
  citations; this backs the Test tab later.

**Errors (plain sentences):**
- "This file is larger than 50 MB."
- "This knowledge base already has 200 documents."
- "That document isn't in your knowledge."

- [ ] **Steps:**
  1. Write the tests:
     - auth and owner scoping (another user gets 404);
     - an upload enqueues a job;
     - the checklist toggles change the scope version and `search` results;
     - deleting a company knowledge base removes it from a connected agent's checklist and search;
     - writes are committed before the response (follow `tests/test_commit_before_response.py`).
  2. Implement.
  3. Commit.

### Task 8: Agent endpoint `/knowledge`

**Files:** create `zerolag/knowledge/agent_routes.py`, mounted at `/knowledge`.

**Interfaces:**
- **`POST /knowledge/search`** (`{query, k?}`) returns
  `{passages: [{n, text, document, unit, page}], refused: bool}`.
  - It is authenticated with the agent's `zlm_` token. Use `proxy.routes._plaintext_token` and
    `tokens.authenticate`, as `/tools` does.
  - The scope is `scope_for_agent(token.agent_id)`; dev tokens get 403 "Knowledge needs an agent
    token.".
  - The limit is 120 calls/min per token.
  - It is metered: each call is recorded in usage with `cost_usd = 0` (no model call) so Activity
    can show knowledge use.
- **The answer** is produced by the agent's own model (the agent template's `knowledge` tool comes in
  plan 3). This endpoint returns passages only, as data the agent must treat as untrusted.

- [ ] **Steps:**
  1. Write the tests:
     - an agent token sees only its checklist scope (Review Focus 1, including another account's
       documents);
     - a dev token gets 403;
     - the rate limit;
     - a revoked token gets 401;
     - passages carry no internal ids beyond the document title, unit and page.
  2. Implement.
  3. Commit.

### Task 9: Ontology management

**Files:** create `zerolag/knowledge/ontology_routes.py`.

**Endpoints:**
- `GET /api/knowledge/ontology`: the account's current ontology, its versions and coverage.
- `POST /api/knowledge/ontology/upload`: YAML or OWL (5 MB). It saves a new version and
  reports skipped constructs.
- `POST /api/knowledge/ontology/draft` (`{kb_id}`):
  - drafts from 3–5 documents' BODY pages: the pages with the most text, skipping the first and
    last 2 pages (the plan 1 lesson that cover pages make poor ontologies);
  - Sonnet through the gateway, metered;
  - it returns a proposed version that is not yet active.
- `POST /api/knowledge/ontology/activate` (`{version}`).
- `GET /api/knowledge/ontology/suggestions`.
- `POST /api/knowledge/ontology/suggestions/{id}` (`{action: accept|reject}`): accept makes a new
  version extending the current one. When graph mode is on for any knowledge base, it re-queues
  extraction only for chunks whose documents mention the label.

- [ ] **Steps:**
  1. Write the tests:
     - upload YAML and OWL;
     - a draft (FakeLLM) uses body pages;
     - activate changes the version;
     - accepting a suggestion creates a version and re-queues only the affected documents;
     - owner scoping.
  2. Implement.
  3. Live smoke (≤ $0.50):
     - create a company knowledge base;
     - upload 3 corpus-1 documents through the API;
     - wait for indexing;
     - draft an ontology;
     - call `/knowledge/search` with an agent token;
     - check the switches change results.
  4. Run `scripts/check`.
  5. Commit.
