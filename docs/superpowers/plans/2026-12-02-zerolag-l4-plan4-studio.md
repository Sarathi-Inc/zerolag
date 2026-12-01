# Zerolag Level 4, plan 4 — Studio: company knowledge, agent knowledge tab, ontology — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** people can do everything plan 2's knowledge API supports from Studio. That covers creating
company knowledge bases, uploading many documents and watching them index, trying a search, giving
each agent its checklist of knowledge, and managing the ontology.

**Architecture:**
- **Typed client:** `lib/knowledge.ts` wraps the `/api/knowledge/*` routes, using the existing
  `api()` helper with relative paths only.
- **New pages:**
  - `/knowledge` — the company knowledge list;
  - `/knowledge/[kbId]` — one knowledge base;
  - `/knowledge/ontology`.
- **The agent tab** `/agents/[id]/knowledge` replaces its "later level" placeholder.
- **Components** live in `components/studio/knowledge/`, built from the existing pieces:
  `page-header`, `empty-state`, `confirm-dialog`, `status-chip`, `citation`, `ui/*`.
- **The sidebar** gains "Knowledge".

**Tech Stack:** the Studio's Next.js (read `apps/studio/AGENTS.md` and the bundled Next docs before
writing code — this version differs from training data), TypeScript, existing UI kit, vitest,
Playwright. Use Node 20: `export PATH=$HOME/.nvm/versions/node/v20.18.2/bin:$PATH`. vitest needs
`NODE_OPTIONS=--experimental-require-module`.

**Spec:** `docs/superpowers/specs/2026-12-01-zerolag-level4-design.md` §6.9 (Studio). The API is
under `services/zerolag/zerolag/knowledge/`: `routes.py`, `ontology_routes.py` and `agent_routes.py`.

## Global Constraints

- **Naming (CLAUDE.md):**
  - user-facing text says "Zerolag";
  - inside an agent's workspace and the agents list it is "agent";
  - the company area is called **"Knowledge"**;
  - copy uses plain sentences;
  - errors shown are the API's sentences (via `errorMessage`);
  - never show ids, keys, URLs or headers.
- **Studio calls only relative `/api/*`.** No new dependencies unless already in the lockfile;
  check the licence of any new one.
- **Consistency:** match the existing pages' layout, spacing, type and colours, both light and dark
  if the app supports both. Use existing components before adding new ones. Minor UX choices are
  pre-approved (memory "UI/UX latitude") and must be listed in each task report.
- **Upload limits are mirrored client-side,** using the server's sentences:
  - "This file is larger than 50 MB."
  - "Zerolag can't read this file type yet."
  - "This knowledge base already has 200 documents."
  - Allowed types: pdf, docx, xlsx, csv, md, html, htm, txt, png, jpg, jpeg.
  - At most 20 files per upload.

  The server remains the authority.
- **Polling:** a knowledge base or agent tab with queued or running documents polls every 3 s and
  stops when none remain or the page is hidden.
- **Accessibility:**
  - every control has a label;
  - switches are real `role="switch"` controls with `aria-checked`;
  - upload works by keyboard as well as drag-and-drop.
- **Checks:** `scripts/check ui` must pass (lint, typecheck, unit tests). The Playwright e2e for
  this plan must pass against the local stack (`docker compose -p zerolag up -d`).

## Review Focus

1. **A document that fails to read.** It shows "failed" with the server's sentence and the filename.
   Deleting it never removes the good version of the same name, matching the plan 2 fix.
2. **Switching a document off** in an agent's tab changes "Try it" results at once. A refresh keeps
   the switch state.
3. **Deleting a company knowledge base** that agents use. A confirm dialog names how many agents
   are connected; afterwards the agent tabs no longer list it.
4. **Many files at once,** with some invalid. The valid ones upload, and each invalid one shows its
   own sentence.
5. **Empty states:** no knowledge bases, an empty knowledge base, an agent with no knowledge, no
   ontology suggestions. Each has a helpful next step.

---

### Task 1: Client, navigation and the company Knowledge list

**Files:**
- Create: `apps/studio/lib/knowledge.ts` (types and calls) and its unit test.
- Create: `app/(studio)/knowledge/page.tsx` and `components/studio/knowledge/kb-list.tsx`.
- Modify: `components/studio/sidebar.tsx`, adding a "Knowledge" item (icon `BookOpen` from the
  existing icon set) after "Agents".

**Interfaces:**
- **`lib/knowledge.ts`** exports typed functions for every `/api/knowledge` route the plan uses:
  - `listBases`, `createBase`, `updateBase` ({name?, graph_enabled?}), `deleteBase`;
  - `listDocuments`, `uploadDocuments(kbId, files, onProgress?)`, `deleteDocument`;
  - `agentKnowledge(agentId)`, `setConnection`, `setDocumentSwitch`, `uploadAgentDocuments`,
    `searchAgent(agentId, query)`;
  - the ontology calls: `getOntology`, `uploadOntology`, `draftOntology`, `activateOntology`,
    `listSuggestions`, `reviewSuggestion`.

  Response types match the API's JSON (read the route files). Uploads use `FormData`.
- **The list page** shows a card or row per knowledge base: name, document count, indexed and
  queued counts, last updated. It has:
  - a "New knowledge base" dialog that asks for a name;
  - rename and delete in a row menu; delete confirms and names how many agents are connected (from
    the API — if the API lacks it, add `connected_agents` to the list response in
    `services/zerolag/zerolag/knowledge/routes.py` with a test);
  - an empty state saying "Add your company's documents once and let any agent use them.", with
    a create button.

- [ ] **Step 1:** write the unit tests:
  - `lib/knowledge.ts` builds the right paths, methods and bodies (mock `fetch`);
  - the client-side upload validation gives the exact sentences.
- [ ] **Step 2:** implement the client, the sidebar item, the list page and its dialogs.
- [ ] **Step 3:** run `scripts/check ui`.
- [ ] **Step 4:** commit with `feat(studio): company knowledge list and client`.

### Task 2: A knowledge base page — documents, upload and try it

**Files:**
- Create: `app/(studio)/knowledge/[kbId]/page.tsx`.
- Create, in `components/studio/knowledge/`: `document-table.tsx`, `upload-zone.tsx`,
  `try-search.tsx`.

**Interfaces:**
- **The header** has the knowledge base name (rename inline) and a graph setting. The graph is a
  switch labelled "Connect facts across documents (graph)" with help text saying it costs more to
  add documents, and it is off by default.
- **`upload-zone`:**
  - accepts drag-and-drop and a file picker (multiple, keyboard-accessible);
  - validates client-side and shows per-file errors;
  - uploads valid files and shows progress;
  - then refreshes the table.
- **`document-table`:**
  - columns for name, status (`status-chip`: queued, reading, ready, failed), pages, added,
    and the cost when non-zero;
  - failed rows show the sentence;
  - a low-quality flag shows "Some pages had little readable text.";
  - delete with confirm;
  - polling per Global Constraints.
- **`try-search`** takes a query box and shows passages, each with its document, page or unit, and
  date if present, using the existing `citation` style. It shows "That isn't in the knowledge I have."
  when refused.

  The knowledge base page needs a knowledge-base-scoped search. If the API only has the agent search,
  add `POST /api/knowledge/bases/{id}/search` to `routes.py` reusing `retrieval.retrieve_passages`
  with a scope of that knowledge base's current documents, plus tests.

- [ ] **Steps:**
  1. Write the unit tests (component tests where the existing suite does them): upload validation per
     file, status chip mapping, the refused message.
  2. Implement.
  3. Run `scripts/check ui`, plus the service tests if `routes.py` changed.
  4. Commit `feat(studio): knowledge base page with uploads and try it`.

### Task 3: The agent Knowledge tab and checklist

**Files:**
- Modify: `app/(studio)/agents/[id]/knowledge/page.tsx`, replacing `LaterLevel`.
- Create, in `components/studio/knowledge/`: `agent-knowledge.tsx` and `checklist.tsx`.

**Interfaces:**
- **"This agent's documents":** the agent's own knowledge base, with an upload zone and a document
  table that has a per-document switch.
- **"Company knowledge":** each connected knowledge base with a switch for the whole base and
  expandable per-document switches. "Add company knowledge" connects an available knowledge base.
- **A summary line,** for example "Using 12 of 15 documents from 2 knowledge bases", so people
  can see what they are testing with.
- **"Try it"** for the agent: reuse `try-search` with `searchAgent`.
- **A "Test with these documents" button** links to `/agents/[id]/test`.
- **Switches** update optimistically, roll back on error with the API sentence, and keep their state
  on refresh.
- Remove "knowledge" from `lib/later-levels.ts` only where the agent tab uses it. Keep the builder's
  capability copy unchanged, because the builder can't plan knowledge agents until plan 3.

- [ ] **Steps:**
  1. Write the tests: the summary line maths, an optimistic toggle rolling back on error.
  2. Implement.
  3. Run `scripts/check ui`.
  4. Commit `feat(studio): agent knowledge tab with checklist`.

### Task 4: Ontology page

**Files:**
- Create: `app/(studio)/knowledge/ontology/page.tsx`.
- Create, in `components/studio/knowledge/`: `ontology-view.tsx` and `suggestions.tsx`.
- Add a link from `/knowledge` ("How Zerolag understands your documents → Ontology").

**Interfaces:**
- **The active version:**
  - entity types with descriptions, aliases and examples;
  - relationships shown as "Type —relation→ Type";
  - base types marked "Shared".
- **Versions list** with "Make active".
- **"Upload an ontology"** accepts YAML or OWL and shows the import report lines (skipped constructs).
- **"Draft from documents"** lets you pick a knowledge base, shows a note that drafting uses a model
  and costs a few cents, and shows the proposed version with "Make active".
- **The suggestions list** shows each label, count and examples, with Accept and Reject. After
  accepting, it shows the re-queued count and any `not_requeued` sentences.

- [ ] **Steps:**
  1. Write the tests: relationship rendering, base types marked, suggestion actions call the API.
  2. Implement.
  3. Run `scripts/check ui`.
  4. Commit `feat(studio): ontology page`.

### Task 5: Activity, usage labels and the end-to-end test

**Files:**
- Modify: the Activity and usage components so knowledge appears with friendly labels: usage source
  "knowledge" shows as "Knowledge (adding documents)", and agent Activity tool rows named
  "knowledge" show as "Knowledge search".
- Create: `apps/studio/e2e/knowledge.spec.ts`.

**The e2e test** follows the existing fixtures for sign-up and the stack:
1. create a knowledge base;
2. upload 2 small text/Markdown fixtures (no model cost: text mode, graph off) plus one invalid file;
3. wait for "ready";
4. "Try it" finds a passage;
5. open an agent's Knowledge tab, connect the knowledge base, switch one document off, and "Try it"
   no longer returns it;
6. refresh and confirm the switch persists;
7. delete the knowledge base and confirm the agent tab no longer lists it;
8. upload a small YAML ontology and confirm the types show.

- [ ] **Steps:**
  1. Implement.
  2. Run `scripts/check` (full) and `npm run e2e -- knowledge.spec.ts`. The known pre-existing
     failures are in templates/task replay only.
  3. Commit `test(studio): knowledge end-to-end`.
