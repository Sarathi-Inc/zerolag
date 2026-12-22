# Level 10 plan 3 — Wikis at three levels and the filtered graph: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A knowledge collection belongs to one of three levels: **yours**, **a department's** or
**the company's**. Each person's searches (Delegate, their agents, the Knowledge page) read only
the documents that person may see, and graph answers never show a fact or entity whose sources are
all hidden from the reader.

**Architecture:**
- Today's standalone knowledge bases (`level = 'company'` in the knowledge package; the Studio
  calls them "collections") become **personal** collections. Nothing moves; no data migration.
- A new service table `knowledge.kb_groups` turns a collection into a **group** collection: the
  company's (no department) or a department's. A group collection keeps its creator's
  `account_id` (storage paths, ingest fairness, its graph and ontology stay as today), but who
  may read it comes from group membership, so it stays when its creator leaves.
- Named editors live in `knowledge.kb_editors` for both kinds. A personal collection is shared
  for reading with the organisation or a department through `shares` (kind `wiki`).
- `orgs/access.py` decides everything: `wiki_level(db, user, kb)` and
  `readable_kb_ids(user_id)` (a SQL select). Scopes are built from that select, so leaving a
  department or a withdrawn share drops documents from every search at once.
- The graph is already filtered by scope in the package (`graph/view.py`: a fact is visible if
  one of its sources is in scope, and it cites only in-scope sources). What's new: graph mode
  reads one account's graph, so a search whose documents span more than one account uses text
  retrieval (owner decision 2026-12-22). Graph mode stays off by default (`retrieval_mode =
  "text"`).
- An upload is paid for by the person who uploads it: `ingest_jobs.payer_id`, and the job's
  `knowledge` token is issued to that person.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres + pgvector; the knowledge package
(`services/knowledge/`, unchanged except where named); Next.js Studio (Node 24), vitest.

**Spec:** `docs/superpowers/specs/2026-12-18-level10-organisations-design.md` (approved),
sections "Knowledge: wikis at three levels", "Agents and AI employees" (what a shared agent
carries), "Admin page", "Testing".

**Parallel work.** Plan 2c (`feat/l10-plan2c`) runs in another worktree. Expected overlaps,
resolved by whichever branch merges second:
- Migrations: both start at `0073`. Renumber on merge.
- `orgs/access.py` (`_live`, kinds) and `orgs/models.py` (`ck_shares_kind`).
- `knowledge/tool.py`: 2c changes `project_id_for`; this plan changes only `search`. Don't
  touch `project_id_for`.
- `sharing/copy.py` (2c): a copy must not carry links to group or shared collections. If 2c
  merged first, Task 5 adds that; if not, 2c's merge must.
- Stay out of skills, previews and the Try page.
- Merge `main` into this branch whenever 2c lands.

## Global Constraints

- Branch `feat/l10-plan3` from main `410d2102`. The first migration is `0073`.
- `orgs/access.py` is the only place access is decided. Routes call it; they never compare
  `account_id` to the user themselves for collections.
- **Levels and who can do what.** Use `wiki_level(db, user, kb) -> "manage" | "edit" | "use" | None`:
  - Personal collection: its owner (`kb.account_id`) gets `manage`. A named editor gets `edit`.
    Someone reached by a `wiki` share (organisation or department, always `use`) gets `use`.
  - Group collection: an editor who is still in the group gets `manage`. Any other member of the
    group gets `use`. An organisation admin of the group's organisation gets `manage` even when
    not in the department (spec "Admin page": the admin names editors and can delete). An admin
    outside the group can't read its documents: see "admin without reading" below.
  - `use`: list documents, search, connect to one's own agents. `edit`: upload, delete documents,
    rename, dismiss failed uploads, switch graph mode. `manage`: everything in `edit`, plus
    editors, sharing (personal only) and deleting the collection.
  - Owner decision 2026-12-22: any editor of a group collection, or an organisation admin, can
    delete it. A personal collection is deleted only by its owner.
  - Admin without reading: an admin who isn't in a department sees that department's
    collections in the list with `can_read: false` (name, department, editors, document count
    only), and can name editors or delete. They never see document titles or search results.
  - People in another organisation get `None`, which routes answer with the existing 404
    sentence `That collection doesn't exist.`
- **Who can start a group collection:** any member of that department (department collection)
  or of the organisation (company collection). The creator becomes its first editor.
- **Editors:** must be in the group (group collection) or in the owner's organisation (personal
  collection). At most 10 per collection. A group collection keeps at least one editor, except
  when the last editor leaves the organisation. Then the collection has no editors, its
  members can still read it, and an admin can name new ones.
- **Agents:** an agent's scope is its own documents plus connected collections **its owner** can
  read now. People an agent is shared with search them through the agent (spec "What a shared
  agent carries"). The builder and AI employee plans attach collections by name, from the
  owner's attachable list in this order: the owner's personal ones, the company's, the owner's
  departments' (by department name, then collection name), then ones shared with the owner.
  The first match by name wins.
- **Delegate** (`scope_for_owner`) reads everything the person can read: their agents' own
  documents, their personal collections, and every readable group or shared collection.
- **Graph:** `retrieve_passages` uses graph mode only when every in-scope document belongs to
  the same `account_id`. That account's graph is read. Otherwise text retrieval is used.
- **Cost:** the uploader pays for an upload's graph extraction (`ingest_jobs.payer_id`, null for
  old rows = `account_id`).
- Copy (verbatim):
  - List sections: `Yours`, `Company`, the department's name, `Shared with you`.
  - Create dialog field `Who can read it`, options `Only you`, `<department name>`,
    `Everyone at <organisation name>`.
  - Read-only note on a collection page: `You can read and search this collection. Its editors change it.`
  - Admin-only note: `You manage this collection but aren't in <department name>, so its documents stay hidden.`
  - Errors: `Only this collection's editors can change it.`,
    `Only its editors or an admin can delete this collection.`,
    `<email> isn't in <group name>.`, `A collection can have at most 10 editors.`,
    `A collection needs at least one editor.`
  - Share-dialog line for an agent with narrower knowledge:
    `People you share with can search <names> through this agent, which is narrower than this share.`
- Errors are plain sentences. A request's writes are committed before the response. Naming
  follows `CLAUDE.md`: the noun stays "collection" in the Studio; "wiki" appears only in code
  (`kind = 'wiki'`).
- Commits: Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A fact with only hidden sources reaches a reader through graph mode or a cached subgraph.**
   The package caches the subgraph by (account, scope version, generation). Two readers with
   different scopes over the same account must get different subgraphs. (Task 2:
   `test_graph_view_per_reader`.)
2. **Someone leaves a department, or a share is withdrawn, while their agent or Delegate keeps
   searching the collection.** The next search must drop it, with no restart and no cache.
   (Task 2: `test_leaving_department_drops_scope_at_once`.)
3. **Two collections with the same name at different levels.** The builder and AI employee
   attach the owner's own one first. A group collection named like a personal one never
   silently replaces it. (Task 2: `test_attach_prefers_own_by_name`.)
4. **An admin outside a department sees document titles** through the list, the detail page,
   search or the agent checklist. (Task 3: `test_admin_outside_department_sees_no_documents`.)
5. **A co-editor's upload bills the collection's creator.** (Task 3:
   `test_upload_bills_uploader`.)

---

### Task 1: Group collections, editors, shares and access

**Files:**
- Create: `services/zerolag/migrations/versions/0073_wikis.py`
- Modify: `services/zerolag/zerolag/knowledge/models.py` (add `KbGroup`, `KbEditor`; `IngestJob.payer_id`)
- Modify: `services/zerolag/zerolag/orgs/models.py` (`ck_shares_kind` adds `'wiki'`)
- Modify: `services/zerolag/zerolag/orgs/access.py`
- Test: `services/zerolag/tests/test_wiki_access.py`, `services/zerolag/tests/test_knowledge_migration.py` (extend)

**Interfaces:**
- Produces:
  - `KbGroup(kb_id PK, org_id, department_id: str | None, created_by, created_at)` in schema `knowledge`. `department_id` null means the company's collection.
  - `KbEditor(kb_id, user_id)` PK both, plus `added_by`, `created_at`.
  - `IngestJob.payer_id: str | None`.
  - `orgs.access.WikiLevel = Literal["manage", "edit", "use"]`
  - `async def wiki_level(db, user: User, kb: KnowledgeBase) -> WikiLevel | None`
  - `async def can_read_wiki(db, user: User, kb: KnowledgeBase) -> bool`: true for `use`, `edit` and `manage`, except an admin who isn't in the group.
  - `def readable_kb_ids(user_id: str) -> Select`: a select of `KnowledgeBase.id` for every `level = 'company'` base the person can read (own personal, editor of, shared with, group member of). It is a pure SQL select, so scopes can embed it.
  - `async def group_label(db, kb_id: str) -> tuple[Literal["personal","company","department"], str | None]` (department name).
  - `_live("wiki")`: a personal collection that still exists (`level = 'company'` and no `kb_groups` row).

- [ ] **Step 1: Write the failing tests** in `test_wiki_access.py`. Reuse the `_user` / `_colleague` helpers' pattern from `tests/test_orgs_shares.py`, and make departments with `orgs.service`.

```python
async def test_personal_owner_manages_stranger_none(db): ...       # owner -> "manage"; same-org member without share -> None; other org -> None
async def test_personal_shared_with_department_is_use(db): ...     # wiki share to dept -> member "use", non-member None
async def test_personal_editor_is_edit(db): ...                    # KbEditor row -> "edit"
async def test_company_collection_every_member_reads(db): ...      # KbGroup(department_id=None): member "use", creator-editor "manage", other org None
async def test_department_collection_members_only(db): ...         # dept member "use"; org member outside dept None
async def test_admin_outside_department_manages_without_reading(db): ...  # wiki_level == "manage", can_read_wiki is False
async def test_editor_who_left_department_is_none(db): ...         # KbEditor row kept but not in dept -> None
async def test_readable_kb_ids_matches_wiki_level(db): ...         # set(readable) == {kb for kb in all if await can_read_wiki(...)} for 4 people
async def test_deleted_collection_share_reaches_nobody(db): ...    # _live("wiki")
```

- [ ] **Step 2: Run them to make sure they fail.**
Run: `cd services/zerolag && uv run pytest tests/test_wiki_access.py -q`
Expected: ImportError on `wiki_level`.

- [ ] **Step 3: Migration `0073_wikis.py`** (revises `0072`). It creates `knowledge.kb_groups` (index on `org_id`, `department_id`) and `knowledge.kb_editors` (index on `user_id`), adds `knowledge.ingest_jobs.payer_id` (nullable), and swaps `ck_shares_kind` to `kind IN ('agent','skill','wiki')`, using the `_swap` pattern from `0072`. The downgrade drops them and restores the check after deleting `wiki` shares. No foreign keys into `knowledge` from `public` (as in `knowledge/models.py`'s note); `department_id` has none either. A deleted department drops readers at read time, and Task 3 removes its rows.

- [ ] **Step 4: Implement the models and the access functions** with the levels in Global Constraints. `readable_kb_ids` is a `union` of four selects: own personal, editor of a personal one, `_reaching(user, "wiki")` thing ids, and group membership (org via `OrgMember`, department via `DepartmentMember` and `Department.org_id`). `wiki_level` and `readable_kb_ids` must agree: the test in Step 1 compares them.

- [ ] **Step 5: Extend `test_knowledge_migration.py`**: upgrade to `0073` and back keeps existing bases readable by their owners, and a `wiki` share row is refused before `0073`.

- [ ] **Step 6: Run the tests.**
Run: `cd services/zerolag && uv run pytest tests/test_wiki_access.py tests/test_knowledge_migration.py tests/test_orgs_shares.py -q`
Expected: PASS.

- [ ] **Step 7: Commit** `feat(orgs): company and department collections, editors, and who may read them`.

---

### Task 2: Scopes, graph, and attaching collections by name

**Files:**
- Modify: `services/zerolag/zerolag/knowledge/scope.py` (`scope_for_agent`, `scope_for_owner`, `delete_kb`)
- Modify: `services/zerolag/zerolag/knowledge/retrieval.py`
- Modify: `services/zerolag/zerolag/knowledge/tool.py` (`search` only)
- Modify: `services/zerolag/zerolag/knowledge/plan.py` (`_company_bases` → `attachable_bases`)
- Modify: `services/zerolag/zerolag/employees/identity.py` (`attach_knowledge`)
- Modify: `services/zerolag/zerolag/knowledge/routes.py` callers of `retrieve_passages` (signature only)
- Test: `services/zerolag/tests/test_wiki_scope.py`, `services/zerolag/tests/test_knowledge_scope.py` (keep green)

**Interfaces:**
- Consumes: `readable_kb_ids`, `can_read_wiki`, `group_label` (Task 1).
- Produces:
  - `scope_for_agent(db, agent_id)`: same signature. Connected bases are limited to `readable_kb_ids(owner_id)` instead of `account_id == owner_id`.
  - `scope_for_owner(db, owner_id)`: same signature. The person's agent bases plus `readable_kb_ids(owner_id)`.
  - `retrieve_passages(db, app, agent_scope, query, *, k=None)`: `owner_id` is removed. Graph mode runs when the scope's documents share one `KnowledgeBase.account_id`, and reads that account.
  - `async def attachable_bases(db, owner_id: str) -> list[tuple[KnowledgeBase, str]]`: (base, origin), origin one of `"yours"`, `"company"`, `"department:<name>"`, `"shared"`, in the Global Constraints order, then by name and id.
  - `delete_kb(db, kb: KnowledgeBase)`: the caller has checked `manage`. It also deletes the base's `KbGroup`, `KbEditor` and `wiki` `Share` rows.

- [ ] **Step 1: Write the failing tests** in `test_wiki_scope.py`:

```python
async def test_delegate_scope_has_readable_collections(kdb): ...        # own + company + own dept + shared; never other dept, never other org
async def test_agent_scope_only_connected_and_owner_readable(kdb): ...  # connection to a dept collection the owner left adds nothing
async def test_leaving_department_drops_scope_at_once(kdb): ...         # same session: remove DepartmentMember -> next scope_for_owner lacks the docs, version changes
async def test_withdrawn_share_drops_scope_at_once(kdb): ...
async def test_graph_view_per_reader(kdb): ...
    # One account graph: Fact F with FactSources in doc A (company collection) and doc B (dept collection);
    # Fact G only in doc B. Reader outside the dept: facts_in_scope(...) has F citing only A, never G;
    # entity names come only from A's mentions. Dept member: F and G.
async def test_mixed_account_scope_uses_text(kdb, monkeypatch): ...
    # retrieval_mode="graph"; scope with docs from two accounts -> retrieve_context not called, hybrid is.
    # Single-account scope -> retrieve_context called with that account.
async def test_attach_prefers_own_by_name(kdb): ...  # personal "Policies" and company "Policies": connect_plan and attach_knowledge both pick the personal one
async def test_attach_finds_company_collection(kdb): ... # only a company "Handbook": connect_plan connects it; missing_names is empty
async def test_attach_knowledge_creates_personal_when_none(kdb): ...  # unchanged behaviour: a new personal base
```

Build graph rows directly (`Entity`, `Mention`, `Fact`, `FactSource` from `zerolag_knowledge.models`) as the package's own `services/knowledge/tests` do. Call `zerolag_knowledge.graph.view.invalidate(account)` between readers only where a real write would.

- [ ] **Step 2: Run them to make sure they fail.**
Run: `cd services/zerolag && uv run pytest tests/test_wiki_scope.py -q`
Expected: FAIL (scopes still owner-only; `attachable_bases` missing).

- [ ] **Step 3: Implement** the scopes, `attachable_bases` (used by `list_for_builder`, `missing_names`, `connect_plan` and `attach_knowledge`; `attach_knowledge` keeps its advisory lock and still creates a missing name as a personal base), the single-account rule in `retrieve_passages` (read the accounts in the same query that loads the floors), and `search` in `tool.py` without the `account_id` lines. `list_for_builder` returns each `company_knowledge` entry with an extra `"level"` field (`"yours"`, `"company"`, `"department"`, `"shared"`). The builder tool's description and prompt text stay unchanged in this task.

- [ ] **Step 4: Run the knowledge tests.**
Run: `cd services/zerolag && uv run pytest tests/test_wiki_scope.py tests/test_knowledge_scope.py tests/test_knowledge_routes.py tests/test_knowledge_agent_routes.py tests/test_builder_knowledge.py tests/test_shared_employee_runs.py -q`
Expected: PASS.

- [ ] **Step 5: Commit** `feat(knowledge): searches read only the collections the person may see`.

---

### Task 3: Collection routes with levels, editors, sharing and payer

**Files:**
- Modify: `services/zerolag/zerolag/knowledge/routes.py` (`_kb`, `_document`, `list_bases`, `create_base`, `patch_base`, `delete_base`, `list_documents`, `delete_document_route`, `dismiss_failed_upload`, `upload_documents`, `search_base`, `agent_checklist`, `set_connection`)
- Create: `services/zerolag/zerolag/knowledge/wiki_routes.py` (editors and shares)
- Modify: `services/zerolag/zerolag/knowledge/jobs.py` (`enqueue` takes `payer_id`; the token goes to `payer_id or account_id`)
- Modify: `services/zerolag/zerolag/orgs/share_routes.py` (`_knowledge`)
- Modify: `services/zerolag/zerolag/orgs/service.py` (deleting a department turns its collections into company collections; removing a member drops their editor rows. See Step 3.)
- Modify: `services/zerolag/zerolag/main.py` (include the new router)
- Test: `services/zerolag/tests/test_wiki_routes.py`, `services/zerolag/tests/test_route_sweep.py` (extend), `services/zerolag/tests/test_share_routes.py` (extend)

**Interfaces:**
- Consumes: Task 1 access, Task 2 `delete_kb(db, kb)`.
- Produces (all under `/api/knowledge`):
  - `GET /bases`: `[{id, name, level, graph, document_count, group: "personal"|"company"|"department", department: {id, name} | null, access: "manage"|"edit"|"use", can_read: bool, owner_email: str | null}]`. `owner_email` is set for `shared` personal ones. Sorted in section order.
  - `POST /bases` body `{name, audience: {kind: "personal"} | {kind: "organisation"} | {kind: "department", id}}`. 403 `Only members of <group name> can start one there.` if the person isn't in it.
  - `GET /bases/{kb_id}/editors` → `{editors: [{user_id, email}]}`. `PUT /bases/{kb_id}/editors` body `{email}`. `DELETE /bases/{kb_id}/editors/{user_id}`. All need `manage`.
  - `GET|PUT /bases/{kb_id}/shares`, `DELETE /bases/{kb_id}/shares/{share_id}`: personal collections only, owner only, audiences organisation or department at `use`. Same body and response shape as `/api/agents/{id}/shares` without `knowledge` and `ownDocuments`. Reuse `orgs.shares` service functions.
  - `_knowledge(db, project)` → `list[{"name", "group", "department"}]`. The share dialog gets `knowledgeNarrower: list[str]` per audience (see Task 4). `GET /api/agents/{id}/shares` keeps `knowledge` (names, unchanged) and adds `knowledgeLevels: [{name, group, department_id}]`.

- [ ] **Step 1: Write the failing tests** in `test_wiki_routes.py`, through `client` with signed-in colleagues:

```python
async def test_list_sections_and_access(client): ...        # owner sees Yours/Company/dept/Shared with access levels
async def test_member_reads_but_cannot_change(client): ...  # use-level: upload/delete/rename -> 403 "Only this collection's editors can change it."
async def test_editor_changes_group_collection(client): ... # upload 202, rename 200
async def test_delete_by_editor_or_admin_only(client): ...  # member 403 "Only its editors or an admin can delete this collection."; editor 204; admin 204
async def test_admin_outside_department_sees_no_documents(client): ...  # list: can_read False, name and count only; GET documents 404; search 404; agent checklist lists it without documents
async def test_other_org_gets_404(client): ...              # every route: 404 "That collection doesn't exist."
async def test_editor_must_be_in_group(client): ...         # 400 "<email> isn't in <group name>."
async def test_editor_cap_and_last_editor(client): ...      # 11th -> 400 cap; removing the last -> 400 "A collection needs at least one editor."
async def test_personal_share_to_department(client): ...    # PUT share; dept member lists it under shared, can search; withdraw -> 404 at once
async def test_upload_bills_uploader(client, app): ...      # editor uploads to creator's company collection: IngestJob.payer_id == editor; issued token owner == editor
async def test_department_deleted_collections_become_company(client): ...
async def test_share_dialog_lists_narrower_knowledge(client): ...  # agent connected to a dept collection: GET shares knowledgeLevels has it with department_id
```

- [ ] **Step 2: Run them to make sure they fail.**
Run: `cd services/zerolag && uv run pytest tests/test_wiki_routes.py -q`
Expected: FAIL.

- [ ] **Step 3: Implement.** Replace `_kb(scope, kb_id, level=...)` with `_wiki(db, user, kb_id, need: Literal["read","edit","manage"])`, which loads the base and calls `wiki_level` / `can_read_wiki`. Returns 404 when unreadable, except `manage` actions by an admin. Returns 403 with the Global Constraints sentences when readable but not allowed. `_document` resolves the base and calls the same check. Agent-own bases (`level = 'agent'`) keep today's agent access path (`AgentById`/`OwnerAgentById`) unchanged.
  - `agent_checklist`: `available` comes from `attachable_bases(owner)` minus connected ones, and each entry gains `group` and `department`. For a viewer who isn't the owner, connected collections the viewer can't read show name only, without documents.
  - `set_connection`: the agent owner must be able to read the base (`can_read_wiki`).
  - Deleting a department (`orgs.service`): its collections become company collections (`department_id = NULL`), so nothing is lost and editors keep them. Write that in the docstring.
  - Removing a member from the organisation deletes their `KbEditor` rows for that organisation's group collections, in the same transaction as today's removal.

- [ ] **Step 4: Extend `test_route_sweep.py`** so the new routes are covered by its unauthenticated and other-user checks, as for existing routes.

- [ ] **Step 5: Run the service tests touched.**
Run: `cd services/zerolag && uv run pytest tests/test_wiki_routes.py tests/test_knowledge_routes.py tests/test_knowledge_agent_routes.py tests/test_knowledge_jobs.py tests/test_route_sweep.py tests/test_share_routes.py tests/test_orgs_routes.py tests/test_commit_before_response.py -q`
Expected: PASS.

- [ ] **Step 6: Commit** `feat(knowledge): company and department collections in the API, with editors and sharing`.

---

### Task 4: Studio: sections, create dialog, editors, sharing, read-only pages

**Files:**
- Modify: `apps/studio/app/(studio)/knowledge/page.tsx`, `apps/studio/components/studio/knowledge/kb-list.tsx`, `collection-dialogs.tsx`, `kb-detail.tsx`, `document-table.tsx`, `upload-zone.tsx`, `checklist.tsx`
- Create: `apps/studio/components/studio/knowledge/editors-panel.tsx`, `apps/studio/components/studio/knowledge/collection-share.tsx`
- Modify: `apps/studio/components/studio/share-dialog.tsx` (`knowledgeLine`)
- Modify: the Studio API types file the knowledge components import from (follow its existing pattern)
- Test: next to each component, following the existing vitest pattern (node-only: test the pure helpers)

**Interfaces:**
- Consumes: Task 3 responses.
- Produces: `function sectionOf(kb: KbSummary): "Yours" | "Company" | string | "Shared with you"` and `function knowledgeLine(knowledge, ownDocuments, levels?, audience?)`. With a narrower collection for the chosen audience, it returns the Global Constraints share-dialog line. A personal collection, or a department collection when the audience is the organisation or another department, counts as narrower.

- [ ] **Step 1: Write the failing tests**: `sectionOf` for the four groups and sort order; `knowledgeLine` with company-only knowledge (no narrower line), with a personal collection, and with a department collection shared to the organisation vs to that same department; the create dialog's `Who can read it` options built from membership (`Only you`, each department the person is in, `Everyone at <org>`).

- [ ] **Step 2: Run them to make sure they fail.**
Run: `cd apps/studio && npx vitest run components/studio/knowledge components/studio/share-dialog`
Expected: FAIL.

- [ ] **Step 3: Implement.**
  - The list shows the sections in order, with `Shared by <email>` on shared ones.
  - The detail page shows the read-only note and hides upload, delete, rename and the graph switch when `access === "use"`. It shows the admin-only note and no documents when `can_read` is false.
  - `editors-panel.tsx` is visible at `manage`.
  - `collection-share.tsx` is shown only for personal collections the person owns. It reuses the audiences and controls of `share-dialog.tsx` where it can.
  - Each checklist entry gets a small level label.

- [ ] **Step 4: Run the Studio checks.**
Run: `scripts/check ui` (Node 24 on PATH)
Expected: lint, typecheck and tests pass.

- [ ] **Step 5: Browser check** with the `run` skill. As two colleagues in one organisation with one department: create a company collection and a department collection. Upload as an editor. As a member outside the department, confirm the department section doesn't appear. As an admin outside the department, confirm the admin note shows. Share a personal collection with the department and withdraw it.

- [ ] **Step 6: Commit** `feat(studio): yours, department and company collections on the Knowledge page`.

---

### Task 5: Builder wording, copies, sweep and docs

**Files:**
- Modify: `services/zerolag/zerolag/builder/tools.py` (`list_knowledge` description: "the person's collections they can attach, with their level"; `OWNER_ADDS_ONLY` unchanged)
- Modify: `services/zerolag/zerolag/knowledge/plan.py` `NOTE` (mention levels)
- Modify (only if plan 2c is on main by then): `services/zerolag/zerolag/sharing/copy.py`. A copy connects only collections the copier can read, and lists the rest as `the owner's knowledge`.
- Modify: `docs/agent-builder-capability-levels.md` (Level 10 status: plan 3 built), `CLAUDE.md` (Levels line), `docs/guide.md` (knowledge section), `README.md` if it describes knowledge levels
- Test: `services/zerolag/tests/test_builder_knowledge.py` (levels in `list_knowledge` output)

- [ ] **Step 1: Write the failing test**: `list_knowledge` output includes each base's `level`, and a company collection appears for a member.

- [ ] **Step 2: Implement** the wording and the docs. In the capability levels doc, record the owner decisions of 2026-12-22 (text retrieval for mixed-account searches; editors or admins delete group collections).

- [ ] **Step 3: Run the full check.**
Run: `caffeinate -i scripts/check`
Expected: everything passes.

- [ ] **Step 4: Run the builder evals** (the builder's tool description changed; about $1).
Run: `cd services/zerolag && uv run python -m zerolag.evals.run --no-cache`
Expected: at least the baseline in `services/zerolag/evals/BASELINE.md`.

- [ ] **Step 5: Commit** `docs: Level 10 plan 3 (company and department collections) built`.
