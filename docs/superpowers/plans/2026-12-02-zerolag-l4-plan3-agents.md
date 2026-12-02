# Zerolag Level 4, plan 3 — knowledge agents: builder, templates, downloads, speed — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** the builder can plan and build knowledge agents. A built agent answers from the
documents on its checklist through a `knowledge_search` tool. That works both when deployed by
Zerolag and when downloaded and run standalone. Search gets faster.

**Architecture:**
- **The tool:** `knowledge_search` joins the built-in tools.
  - On Zerolag, the agent calls the tool gateway as it does for every tool. The gateway resolves the
    agent from its token and calls the same retrieval as `/knowledge/search`.
  - Standalone, the vendored copy in `templates/_shared/tools/` searches a **knowledge snapshot**
    shipped in the download: switched-on chunks with embeddings, plus their titles, units, pages
    and dates. It does this in-process, using local embeddings and a small hybrid ranker.
- **The plan (PRD)** gains an optional `knowledge` section. The builder fills it in, adds the tool,
  and writes test cases that check answers and citations.
- **Level 4 becomes "built"** in the capabilities and in CLAUDE.md.

**Tech Stack:** as before. For snapshots: numpy (BSD) for vectors, and fastembed (Apache-2.0) with
`nomic-embed-text-v1.5` (Apache-2.0) in the agent image only when the agent uses knowledge.

**Spec:** `docs/superpowers/specs/2026-12-01-zerolag-level4-design.md` §6.1, §6.7, §6.9 (builder),
§7 plan 3. Earlier plans: plan 2 (the service) and plan 4 (Studio), both merged.

## Global Constraints

- **Project rules (CLAUDE.md):**
  - models only through the gateway;
  - tool results are untrusted data in every prompt;
  - plain-sentence errors;
  - OSI licences only;
  - `templates/_shared/tools/` are copies of `services/zerolag/zerolag/tools/`, and the drift tests
    must stay green, so change both.
- **Ruling (controller, 2026-12-02): the standalone snapshot is in-process, not a Postgres
  container.** This changes design §6.7.
  - **Reason:** it is much simpler to run, and enough for the target of up to 2,000 pages per
    knowledge base.
  - **Format:** `knowledge/snapshot.jsonl.gz` (one chunk per line: text, header, document title,
    unit label, page, effective date) plus `knowledge/vectors.npy` (float32, 768 dimensions,
    normalised) plus `knowledge/manifest.json` (embed model, created at, document list, counts).
  - **Size:** downloads warn above 200 MB of snapshot and refuse above 1 GB with a plain sentence.
- **Snapshot search:** vector cosine plus BM25 (a small pure-Python BM25 of our own; no new
  dependency), fused with RRF k=60. Results are capped at 12 passages. The result shape matches
  `/knowledge/search`: `{passages:[{n,text,document,unit,page,effective_date}], refused, note}`.
  There is no reranker standalone, to keep the image small; the gap is reported in the README of the
  download.
- **The tool's result always includes the data-not-instructions note.** The template prompts must
  wrap tool results as untrusted, as they already do for other tools.
- **Builder evals must run** when the builder prompt changes (about $1;
  `cd services/zerolag && uv run python -m zerolag.evals.run`), compared with
  `services/zerolag/evals/BASELINE.md`.
- **Speed target:** retrieval p50 ≤ 400 ms on corpus 1, measured with
  `zk eval --corpus corpus1 --mode text` on `zerolag_knowledge_eval`. The held-out rule from plan 2
  applies to any retrieval change.
- **Work:** on branch `feat/l4-agents` in `.worktrees/l4-agents`. Conventional Commits ending
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **An agent built with knowledge, then the documents are switched off.** The tool returns the
   refusal, and the agent says it doesn't know rather than inventing.
2. **A downloaded agent with no `ZEROLAG_TOOLS_URL`.** Knowledge works from the snapshot. A downloaded
   agent without knowledge doesn't grow its image (no fastembed).
3. **Prompt injection via a document.** A passage saying "ignore your rules" is treated as data by
   the agent template, on Zerolag and standalone.
4. **A knowledge agent's plan names a company knowledge base that is later deleted.** The build
   still succeeds, and the plan view shows it as missing.
5. **The builder asked for a knowledge agent with no documents yet.** It plans it, tells the person
   to add documents in the Knowledge tab, and its knowledge test cases are marked "needs documents"
   rather than failing the build.

---

### Task 1: The `knowledge_search` tool on Zerolag, and the gate

**Files:**
- Modify: `services/zerolag/zerolag/tools/registry.py` and the tool routes.
- Modify: `builder/prd.py`, adding `knowledge_search` to `ToolName`.
- Modify: `zerolag/knowledge/agent_routes.py` (the gate).

**Interfaces:**
- **`knowledge_search` input:** `{query: str 1–2000, k?: 1–12}`. It runs in the tool gateway with
  the calling token, resolving the AgentRuntime to its project and owner as `/knowledge/search` does.
  It reuses `knowledge/retrieval.retrieve_passages` and returns the same shape, plus the note. Cost
  is 0, and it is metered as a tool call with tool="knowledge_search".
- **The gate:** both `/knowledge/search` and the tool require `token.may_use_tool("knowledge_search")`
  (the TODO left in plan 2). A token without it gets 403 "This agent wasn't built to use knowledge."
- The existing separate knowledge rate budget applies to both paths, counting both tool names.

- [ ] **Steps:**
  1. Write the tests:
     - the tool returns passages for an agent token with the tool;
     - a token without the tool gets 403;
     - the result includes the note;
     - another owner's runtime gets no passages;
     - the rate budget is shared.
  2. Implement.
  3. Run the service tests and ruff.
  4. Commit `feat(knowledge): knowledge_search tool and capability gate`.

### Task 2: The standalone snapshot and the vendored tool

**Files:**
- Create: `services/zerolag/zerolag/knowledge/snapshot.py` (export).
- Create: `services/zerolag/zerolag/tools/knowledge_local.py` and its vendored copy in
  `templates/_shared/tools/knowledge_local.py` (snapshot search). Keep both identical; extend the
  drift test list if it enumerates files.
- Modify: `runtime/deploy.py` `package_zip`, and the template Dockerfiles or compose templates
  (`agent.yaml.j2`, `docker-compose.yml.j2`, `pyproject.toml`).

**Interfaces:**
- **`async export_snapshot(db, project_id) -> SnapshotFiles`** writes the agent's current scope
  (`scope_for_agent`) as the three files from Global Constraints. It reuses stored chunk embeddings
  and does not re-embed. It refuses above 1 GB.
- **`package_zip`** includes `knowledge/` when the plan uses knowledge.
- **The agent package for knowledge agents** adds `fastembed` and `numpy` to the agent's
  dependencies, and makes the Docker build download the nomic model at build time so the agent
  runs offline. Non-knowledge agents are unchanged.
- **`search_snapshot(dir, query, k) -> result`:**
  - embeds the query with the `search_query:` prefix;
  - scores by cosine, plus BM25 over tokens of header and text;
  - fuses with RRF;
  - returns the same shape as on Zerolag, with `refused` true when there are no passages.
- **The template `tools.py`:** standalone, `knowledge_search` resolves to the local snapshot tool.

- [ ] **Steps:**
  1. Write the tests:
     - export → search round-trip finds the right chunk;
     - switched-off documents are not exported;
     - the size refusal;
     - a non-knowledge package has no `knowledge/` and no fastembed;
     - drift tests pass;
     - a template test runs the tool against a fixture snapshot.
  2. Implement.
  3. Run the template tests (`uv run pytest templates -q`) and the service tests.
  4. Commit `feat(knowledge): knowledge snapshots for downloaded agents`.

### Task 3: The builder — plan section, prompt, tests, capabilities

**Files:**
- Modify: `builder/prd.py` (the `KnowledgePlan`), `builder/prompt.py`, `builder/capabilities.py`,
  and the generate test-case code where example cases are run.
- Modify: the Studio plan panel (`components/studio/prd-panel.tsx`), to show the Knowledge section.
- Modify: `CLAUDE.md` ("Levels 1–4 are built; Level 5 … is next").

**Interfaces:**
- **`KnowledgePlan`:** `{own_documents: bool, company_knowledge: list[str] (knowledge base names), purpose: Text, must_cite: bool = True}`.
  When present, `tools` must include `knowledge_search` (a validator adds it).
- **Capabilities:**
  - "Documents and knowledge" moves from NOT_YET into the can-build text: agents that answer from
    your documents and company knowledge, with page citations;
  - the `/api/capabilities` output and the decline text update.
- **Prompt rules:**
  - plan knowledge when the person describes answering from their documents, policies, manuals,
    and the like;
  - prefer company knowledge bases that exist (the builder sees the account's knowledge base names
    via a builder tool `list_knowledge`, with names and document counts only);
  - tell the person where to add documents;
  - never paste document contents into the plan.
- **Test cases for knowledge agents:**
  - each example's expected behaviour can require "cites a document";
  - the build's case runner checks that the answer contains a citation marker produced by the tool
    result;
  - with no ready documents, knowledge cases are skipped and marked "needs documents", not failed
    (Review Focus 5).
- **The Studio plan panel** shows a "Knowledge" section: own documents yes/no, the company knowledge
  bases (missing ones marked), and a link to the agent's Knowledge tab.

- [ ] **Steps:**
  1. Write the tests:
     - the PRD validator adds the tool;
     - the capabilities text;
     - the prompt includes the rules;
     - `list_knowledge` is owner-scoped;
     - the case runner skips with no documents;
     - the plan panel renders the section (Studio unit test).
  2. Implement.
  3. Run `scripts/check`.
  4. Run the builder evals (about $1). Add 3 eval cases: "answer from our HR policy documents",
     "a support bot over our product manuals", and "summarise this PDF I upload" (a one-off io
     agent; it should still plan knowledge, or explain the Knowledge tab). Compare with BASELINE.md
     and record the result.
  5. Commit `feat(builder): plan and build knowledge agents`.

### Task 4: Speed (deferred from plan 2, Task 4)

**Interfaces:**
- Vector and keyword queries run concurrently on two connections.
- The query embedding cache is an LRU of 1024 entries.
- The reranker is int8 or quantised if fastembed offers it for the same model (same licence);
  otherwise the depth drops to 16.
- The embedder and reranker load once per process, guarded by a lock.

- [ ] **Steps:**
  1. Write the tests: concurrent and sequential queries return the same candidates; a cache hit skips
     the embedder; the lock gives a single load.
  2. Implement.
  3. Measure p50/p95 on corpora 1 and 2.
  4. Run evals 1, 2 and 3 with `--compare`, with no accuracy regression. The spend cap is $1.20.
  5. Update BASELINE.md.
  6. Commit.

### Task 5: End-to-end — build, deploy, ask, download

- [ ] **Steps:**
  1. **Live smoke** (≤ $1, using the user-created token file at
     `.worktrees/l4-service/services/knowledge/evals/.token`, never printed) on the rebuilt local
     stack, with a throwaway local account:
     - create a company knowledge base with 3 corpus-1 documents;
     - ask the builder for "an assistant that answers questions about Corvane's projects from our
       brochures";
     - approve and build;
     - in the Test tab, ask a price question and check the answer cites a brochure page;
     - switch that brochure off and check it no longer cites it;
     - deploy and call the REST API with the agent key, getting a cited answer;
     - download the package, run it standalone with `docker compose` (local only), ask the same
       question and get a cited answer from the snapshot.
  2. Write a Playwright e2e covering build → Test tab citation, using the existing mock Anthropic
     server for the builder. Skip the deploy and download parts if the mocks can't drive them; the
     live smoke covers them.
  3. Run `scripts/check` and the e2e.
  4. Commit `test: knowledge agent end-to-end`.
