# Agent Collaborators, Plan 1: Sharing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An agent's owner creates a single-use invite link; a signed-in user who accepts it can work on that one agent (builder chat, builds, tests, activity, feedback, improvements) while every read, write and cost stays the owner's.

**Architecture:** Two tables (`project_collaborators`, `project_invite_links`) and one access dependency, `agent_access`, that resolves the path's `project_id` for the owner *or* a collaborator and returns an `OwnerScope` built on the **owner's** id. Per-agent routes switch from `owner_scope` to that dependency (or to `owner_only_access` for owner-only actions); everything else keeps `owner_scope`, so a route not converted fails closed (404). New `zerolag/sharing/` package holds the tables, access rules and sharing routes. Studio gets a Share dialog, an invite page, a "Shared with me" list and collaborator-aware headers.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (vitest).

**Spec:** `docs/superpowers/specs/2026-12-15-agent-collaborators-design.md`

## Global Constraints

- Plan 1 covers **agents only**. AI employees (projects with an `Employee` row) **cannot be shared yet**: creating a link or accepting one for an employee project is refused with "AI employees can't be shared yet." Employee and `/api/assistant/*` routes are not touched (plan 2).
- A collaborator acts **as the owner** for that one agent: `OwnerScope(db, project.owner_id)`; all costs land on the owner (owner's decision: owner pays).
- Strangers get **404 "Not found"** on every agent route (nothing reveals the agent exists). Collaborators on an owner-only route get **403 "Only the agent's owner can do that."**
- Owner-only: deploy, undeploy, get deployment, webhook secret, package.zip, autonomy (all three), changes/revert, improvement approve, knowledge attach/detach/upload, agent app permissions, sharing management (except a collaborator removing themselves).
- Invite link: random 32-byte url-safe token, only its sha256 stored; **single use**; **expires after 7 days**; owner can cancel. URL: `{settings.studio_base_url}/invite/{token}`.
- Up to **10 collaborators** per agent.
- A collaborator loses access when the owner's account is disabled or the agent is deleted.
- Exact sentences: "This invite link has expired." / "This invite link has already been used." / "This invite link was cancelled." / "This is your own agent." / "This agent already has 10 collaborators." / "AI employees can't be shared yet." / "Only the agent's owner can do that."
- The word shown to people is "collaborator". Errors are plain sentences; writes commit before the response (`Db`); Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Tests: `scripts/check` now runs service tests in parallel on the test Postgres (`docker compose -p zerolag up -d testdb`, port 5433); focused runs use `uv run pytest <files>`.

## Review Focus

- **A forwarded link opened by a third person after it was used**: "already used", no access. Test in Task 2.
- **Owner disabled while a collaborator is working**: the next request 404s. Test in Task 1.
- **A route missed in conversion**: collaborator gets 404, never the owner's data via another path (e.g. `GET /api/projects` must not list shared agents mixed with own). Test in Task 4 (list) and the sweep in Task 3b.
- **Collaborator removing themselves vs removing others**: may leave; may not remove anyone else (403). Test in Task 2.
- **Two people typing in the builder at once**: second gets the existing 409 busy sentence, not a corrupted chat. Covered by the existing lock; assert in Task 4.

---

### Task 1: Tables and the access dependency

**Files:**
- Create: `services/zerolag/zerolag/sharing/__init__.py`, `sharing/models.py`, `sharing/access.py`
- Create: `services/zerolag/migrations/versions/0040_sharing.py` (`down_revision = "0039"`)
- Test: `services/zerolag/tests/test_sharing_access.py`

**Interfaces:**
- Produces:
  - `ProjectCollaborator` (`project_collaborators`): `project_id` FK projects CASCADE, `user_id` FK users CASCADE, `added_by` (user id, nullable, SET NULL), `created_at`; PK (`project_id`, `user_id`).
  - `ProjectInviteLink` (`project_invite_links`): `id` (`new_id("inv")`), `project_id` FK CASCADE, `token_hash` unique, `created_by` FK users SET NULL, `created_at`, `expires_at`, `used_by` (nullable), `used_at` (nullable), `revoked_at` (nullable).
  - `@dataclass(frozen=True) class AgentAccess: scope: OwnerScope; project: Project; user: User; role: Literal["owner", "collaborator"]; owner: User`
  - `async def agent_access(project_id: str, db: Db, user: User = Depends(current_user)) -> AgentAccess` — loads the project (`kind == "agent"`); owner → role owner; a `ProjectCollaborator` row and owner not disabled → role collaborator; else 404 "Not found".
  - `async def owner_only_access(access: AgentAccess = Depends(agent_access)) -> AgentAccess` — 403 for collaborators.
  - Aliases: `Agent = Annotated[AgentAccess, Depends(agent_access)]`, `OwnerAgent = Annotated[AgentAccess, Depends(owner_only_access)]`.
  - `def is_employee_project(db, project_id) -> Awaitable[bool]` (an `Employee` row exists).

- [ ] **Step 1: Write the failing tests** (drive through a tiny test router mounted in the test app, or call the dependency directly)

```python
async def test_owner_gets_owner_role(...):      access.role == "owner"; access.scope.owner_id == owner.id
async def test_collaborator_acts_as_owner(...): access.role == "collaborator"; access.scope.owner_id == owner.id; access.user.id == helper.id
async def test_stranger_gets_404(...)
async def test_assistant_project_is_404(...)    # kind="assistant"
async def test_disabled_owner_hides_from_collaborator(...)  # owner.disabled_at set → 404 for helper
async def test_owner_only_refuses_collaborator(...)  # 403 "Only the agent's owner can do that."
```

- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_sharing_access.py -v` — FAIL (no module).
- [ ] **Step 3: Implement** models, migration (upgrade/downgrade), `access.py`. Register models where the app imports models (follow how `accounts.models` is imported for metadata).
- [ ] **Step 4: Run** the test file — PASS; `uv run ruff check . && uv run ruff format --check .`.
- [ ] **Step 5: Commit** `feat(sharing): collaborators, invite links and agent access`.

---

### Task 2: Sharing API (links, accept, collaborators)

**Files:**
- Create: `services/zerolag/zerolag/sharing/service.py`, `sharing/routes.py`; register router in `app.py`
- Test: `services/zerolag/tests/test_sharing_routes.py`

**Interfaces:**
- Consumes: Task 1.
- Produces (all session routes, JSON, `Db`):
  - `POST /api/projects/{project_id}/invite-links` (`OwnerAgent`) → 201 `{"id", "url", "expiresAt"}`. Refuses employee projects (400 "AI employees can't be shared yet.") and when 10 collaborators exist (409 "This agent already has 10 collaborators.").
  - `GET /api/projects/{project_id}/sharing` (`OwnerAgent`) → `{"collaborators": [{"userId", "email", "addedAt"}], "links": [{"id", "createdAt", "expiresAt"}]}` (links: unused, unrevoked, unexpired only).
  - `DELETE /api/projects/{project_id}/invite-links/{link_id}` (`OwnerAgent`) → 204 (sets `revoked_at`); 404 unknown.
  - `DELETE /api/projects/{project_id}/collaborators/{user_id}` (`Agent`) → 204. Owner may remove anyone; a collaborator only themselves (else 403 "Only the agent's owner can do that.").
  - `GET /api/invites/{token}` (signed in) → `{"state": "ok"|"expired"|"used"|"cancelled"|"own"|"employee"|"full", "message": <sentence or null>, "agentTitle", "ownerEmail", "projectId"}`; unknown token → 404 "This invite link isn't valid."
  - `POST /api/invites/{token}/accept` → 200 `{"projectId"}`; non-ok states → 409 with the state's sentence. Already a collaborator → 200 without consuming the link. Otherwise inserts the collaborator and marks the link used (`used_by`, `used_at`) in one transaction, using `SELECT … FOR UPDATE` on the link so two clicks can't both succeed.
  - `def link_url(settings, token) -> str`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_owner_creates_link_and_helper_accepts(...)   # url startswith studio_base_url + "/invite/"; accept → helper's agent_access works
async def test_link_is_single_use(...)                       # third user: GET state "used", accept 409 "This invite link has already been used."
async def test_expired_link(...)                             # expires_at in the past → "This invite link has expired."
async def test_cancelled_link(...)                           # DELETE link → "This invite link was cancelled."
async def test_owner_opening_own_link(...)                   # state "own", "This is your own agent."
async def test_employee_projects_cannot_be_shared(...)       # 400 "AI employees can't be shared yet."
async def test_ten_collaborators_max(...)
async def test_collaborator_can_leave_but_not_remove_others(...)
async def test_collaborator_cannot_manage_sharing(...)       # POST invite-links / GET sharing → 403
async def test_stranger_sharing_routes_404(...)
```

- [ ] **Step 2: Run** `uv run pytest tests/test_sharing_routes.py -v` — FAIL.
- [ ] **Step 3: Implement.** Token via `secrets.token_urlsafe(32)`, hash like login sessions (`accounts.service.hash_token`).
- [ ] **Step 4: Run** sharing tests + `tests/test_route_sweep.py` + `tests/test_commit_before_response.py` — PASS; ruff clean.
- [ ] **Step 5: Commit** `feat(sharing): invite links and collaborator management`.

---

### Task 3a: Open the building routes to collaborators

**Files:** `zerolag/builder/routes.py`, `zerolag/generate/routes.py`, `zerolag/runtime/preview.py`, `zerolag/runtime/activity.py`
**Test:** `services/zerolag/tests/test_sharing_routes_open.py`

**Interfaces:** Consumes `Agent`/`AgentAccess` (Task 1). Replace `scope.get(Project, project_id)` and the files' `_owned` helpers with `Agent` so the project and an owner-built `OwnerScope` come from `access`; any id used for writes/costs must be `access.project.owner_id` (already true except `project_usage`, which must pass the **owner** `User` (`access.owner`) to `usage_summary`).

Collaborator **allowed**: `GET /{id}`, `GET /{id}/usage`, `GET /{id}/versions`, `POST /{id}/messages`, `POST /{id}/approve`; generate `GET /{id}/build`, `POST /{id}/rebuild`, `POST /{id}/rebuild-template`; all 15 preview routes; all 4 activity routes.

- [ ] **Step 1: Write the failing tests:** one parametrized test over the allowed routes asserting a collaborator gets the same status class as the owner (use the existing fakes in conftest for preview/build), plus `test_builder_turn_cost_lands_on_owner` (usage event `owner_id == owner.id` after a collaborator's message) and `test_stranger_still_404` over the same list.
- [ ] **Step 2: Run** — FAIL (collaborator 404).
- [ ] **Step 3: Implement** the conversions.
- [ ] **Step 4: Run** the new file + `tests/test_builder_loop.py tests/test_generate_build.py tests/test_agent_proxy.py` and the preview/activity test files (`grep -l "preview\|/runs" tests/test_*.py`) — PASS; ruff clean.
- [ ] **Step 5: Commit** `feat(sharing): collaborators can build, test and read activity`.

---

### Task 3b: Remaining agent routes (open or owner-only)

**Files:** `zerolag/versions/routes.py`, `zerolag/feedback/routes.py`, `zerolag/improve/routes.py`, `zerolag/runtime/deploy.py`, `zerolag/autonomy/routes.py`, `zerolag/knowledge/routes.py` (`_agent` at :129 and its 5 routes)
**Test:** extend `tests/test_sharing_routes_open.py`

Collaborator **allowed** (`Agent`): versions `GET changes`, cases list/add/edit/remove, `POST cases/runs`, `GET cases/runs/latest`, `GET cases/runs/{run_id}`; all 7 feedback routes; improve start, latest, get, retry, discard; knowledge `GET /api/knowledge/agents/{agent_id}` and `POST …/search`.
**Owner-only** (`OwnerAgent`, 403 for collaborators): `POST changes/revert`; `POST improvements/{iid}/approve`; all 5 deploy routes; all 3 autonomy routes; knowledge `PUT …/connections/{kb_id}`, `PUT …/documents/{document_id}`, `POST …/documents`. Connections app-permission routes stay as they are (they key on `user.id`, so collaborators already get 404).

- [ ] **Step 1: Write the failing tests:** parametrized allowed list (collaborator succeeds); parametrized owner-only list (collaborator 403 exact sentence, owner unchanged); a **sweep test** that walks every app route whose path contains `{project_id}` or `/agents/{agent_id}` and asserts each is classified in one of the two lists or an explicit `NOT_SHARED` list (employees/assistant/connections), so a future route must be classified.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement** the conversions (knowledge `_agent` takes the access's project; `scope` from access).
- [ ] **Step 4: Run** the sharing tests + `tests/test_case_runs.py tests/test_feedback_*.py tests/test_improve_*.py tests/test_knowledge_agent_routes.py tests/test_knowledge_routes.py tests/test_level8_autonomy_api.py` and deploy tests — PASS; ruff clean.
- [ ] **Step 5: Commit** `feat(sharing): classify the remaining agent routes for collaborators`.

---

### Task 4: Who wrote it, what I can do, and Shared with me (API)

**Files:** `zerolag/builder/loop.py` (`run_turn` :82, user message ~:130), `zerolag/builder/routes.py` (`get_project`, new list route), `zerolag/builder/tools.py` (`ui_message` unchanged)
**Test:** `services/zerolag/tests/test_sharing_project_views.py`

**Interfaces:**
- `run_turn(..., author_email: str | None = None)`: when set, the user message dict gets `"author": author_email`. The route passes `access.user.email` only when `access.role == "collaborator"` (owner messages stay as today).
- `GET /api/projects/{project_id}` adds `"access": {"role": "owner"|"collaborator", "ownerEmail": str}`.
- `GET /api/projects/shared` (declare **before** `/{project_id}`) → list of the same row shape as `GET /api/projects` for agents the user collaborates on, each plus `"ownerEmail"`. `GET /api/projects` stays own-only.

- [ ] **Step 1: Write the failing tests**

```python
async def test_collaborator_message_records_author(...)   # last user message has "author" == helper.email; owner's has no "author"
async def test_project_reports_role(...)                   # owner: role owner; helper: role collaborator, ownerEmail
async def test_shared_list(...)                            # helper sees the agent in /shared with ownerEmail; not in /api/projects; owner's /shared is empty
async def test_second_turn_while_busy_is_409(...)          # existing BusyError sentence when helper sends during owner's turn
```

- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4: Run** + `tests/test_builder_loop.py` — PASS; ruff clean.
- [ ] **Step 5: Commit** `feat(sharing): message authors, access role and the shared list`.

---

### Task 5: Studio — Share, invite page, Shared with me

**Files:**
- Create: `apps/studio/lib/data/sharing.ts` (export from `lib/data/index.ts`), `apps/studio/app/invite/[token]/page.tsx`, `apps/studio/components/studio/share-dialog.tsx`
- Modify: `apps/studio/components/studio/agent-header.tsx` (`ProjectAgentHeader` :75 action row → Share button for owners; "Shared by <ownerEmail>" for collaborators), `apps/studio/app/(studio)/agents/page.tsx` (Shared with me section from `GET /api/projects/shared`), `apps/studio/lib/data/types.ts` (`access` on the project, `author` on messages), the builder message component (show "from <author>" on messages with `author`), the sign-in page (support `?next=` — only same-origin paths starting with `/`), deploy panel / autonomy / revert / approve-improvement / knowledge-edit controls hidden when `access.role === "collaborator"`.
- Test: `apps/studio/tests/sharing.test.tsx`

Share dialog (owner): "Create invite link" → shows the URL with Copy; lists collaborators (email, Remove) and open links (expires date, Cancel); note "Anyone who opens this link while signed in can help with this agent. It works once and expires in 7 days." Not shown for AI employees.
Invite page: not signed in → redirect to `/sign-in?next=/invite/<token>`; signed in → "Join <agentTitle> as a collaborator? Shared by <ownerEmail>" with Join → accept → `/agents/<projectId>`; non-ok states show the API's sentence.
Collaborator header: "Shared by <ownerEmail>" and a "Leave" action (removes self, confirm via `confirm-dialog.tsx`).

- [ ] **Step 1: Write the failing tests** (node env; `renderToStaticMarkup` + pure helpers, as in `tests/admin.test.tsx`): share dialog lists collaborators and links; invite view per state; Shared with me renders owner email; owner-only controls absent for collaborator; `safeNext("/invite/x") === "/invite/x"`, `safeNext("https://evil.test") === null`, `safeNext("//evil.test") === null`.
- [ ] **Step 2: Run** `cd apps/studio && npx vitest run tests/sharing.test.tsx` (PATH=/opt/homebrew/opt/node@24/bin:$PATH) — FAIL.
- [ ] **Step 3: Implement.** Read `apps/studio/AGENTS.md` first; reuse `Dialog`, `confirm-dialog`, `PageHeader`, `FieldError`, `toast`.
- [ ] **Step 4: Run** `scripts/check ui` — PASS.
- [ ] **Step 5: Commit** `feat(studio): share an agent with a collaborator`.

---

### Task 6: Docs

- [ ] Update `README.md` (a short "Sharing an agent" section: who can do what, links single-use/7 days, owner pays, AI employees in a later step) and `docs/agent-builder-capability-levels.md` only if it lists platform features (don't change levels).
- [ ] Run `scripts/check` (full) — PASS. Commit `docs: sharing an agent with a collaborator`.
