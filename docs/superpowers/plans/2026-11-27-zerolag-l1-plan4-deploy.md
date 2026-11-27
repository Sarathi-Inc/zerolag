# Zerolag Level 1 — Plan 4: Test + deploy — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A person can chat with their Ready agent on the Test tab, where it runs in its own container (the same image that gets deployed). Then they press **Deploy** and get an API key plus working REST, MCP and A2A endpoints at `http://localhost:8000/agents/<slug>/…`. They can call those with `curl`, an MCP client or A2A. They can also download the package as a zip.

**Architecture:**
- **Containers:** a `runtime` package in `services/zerolag` builds an agent image from the stored package files. It starts containers through the local Docker socket (Docker SDK for Python, Apache-2.0) on the compose network. The approved addendum allows mounting that socket **for local use only**.
- **Two containers per agent:**
  - *Preview* (Test tab): started on demand and stopped after 30 minutes idle. Zerolag talks to it server-side, injecting the preview `AGENT_API_KEY`. The browser never sees that key.
  - *Deployed*: long-running, with a per-agent `agent` model token. A public reverse proxy route `/agents/<slug>/{path}` streams to it; the agent enforces its own bearer `AGENT_API_KEY`.
- **Model calls:** both containers call Zerolag's gateway at `http://api:8000/gateway`, so all usage is metered against the owner's cap.

**Tech Stack:** existing. New: `docker` (docker-py, Apache-2.0) in the API.

**Spec:** `docs/superpowers/specs/2026-11-27-zerolag-l1-completion-design.md` §4.1–4.2 and §5 (Plan 4 row); `2026-11-27-zerolag-level1-design.md` §5.6–5.8.

## Global Constraints

- **Product name:** **Zerolag** in user-facing text.
- **Containers:** only containers and images Zerolag creates are touched. Each is labelled `zerolag.managed=true`, `zerolag.owner=<owner_id>`, `zerolag.project=<project_id>` and `zerolag.role=preview|deployed`. Every list, stop or remove call filters by `zerolag.managed=true`, and never touches anything else. Names follow `zl-<role>-<slug>`. Images are tagged `zerolag-agent/<slug>:<build_id>`.
- **Container limits:** 512 MB memory, 1 CPU, pids limit 256, `restart: unless-stopped` for deployed and `no` for preview. No host ports are published. Containers join the compose network (`ZEROLAG_DOCKER_NETWORK`, default `zerolag_default`) only.
- **Agent env:**
  - `MODEL` = the PRD `modelTier.modelId`
  - `MODEL_BASE_URL=http://api:8000/gateway` (configurable through `ZEROLAG_AGENT_GATEWAY_URL`)
  - `MODEL_API_KEY` = a `zlm_` token of purpose `preview` (preview) or `agent` with `agent_id` (deployed)
  - `AGENT_API_KEY` = random 32-byte urlsafe, stored hashed. The deployed key is shown to the person **once**. The preview key never leaves the server: it is held in memory only, never stored in the database.
  - `PUBLIC_URL=http://localhost:8000/agents/<slug>` (configurable base through `ZEROLAG_PUBLIC_BASE_URL`)
  - `DATABASE_URL` unset, so the agent uses SQLite inside the container. Run history is ephemeral per container in Level 1; Plan 5 surfaces it.
- **Preview token lifetime:** preview model tokens already expire after 15 minutes (age check). Preview sessions re-issue a fresh token on each start. A preview session longer than 15 minutes restarts the container with a new token. Simplest acceptable rule: preview sessions are capped at 15 minutes, then the person clicks "Start again".
- **Agent model tokens (deployed)** don't expire. They are revoked on undeploy or redeploy.
- **Slug:** lowercase, `[a-z0-9-]`, from the agent name, unique per Zerolag instance (suffix `-2`, `-3`…). It is fixed at first deploy.
- **The public agent proxy `/agents/<slug>/{path:path}`:**
  - It forwards method, path, query, body and headers (`Authorization`, `Content-Type`, `Accept`, `Mcp-Session-Id`, `Mcp-Protocol-Version`, `Last-Event-ID`).
  - It streams responses, including SSE for MCP, and strips hop-by-hop headers.
  - Request bodies are capped at 1 MB (→ 413).
  - It times out after 120 s.
  - An unknown slug, or an agent not deployed → 404 `{"detail": "No agent is deployed at this address."}`.
  - A container not running → 503 `{"detail": "This agent isn't running right now."}`.
  - No Zerolag cookie auth is applied: the agent's own bearer auth applies.
- **Preview proxy** `POST /api/projects/{id}/preview/runs` and `/preview/conversations…`: owner-scoped, requires login and `require_json`, injects the preview key, and returns the agent's JSON as is.
- **Deploy** runs only when the project is `ready` and its latest build is `ready`. Wrong state → 409 "Build and test the agent before deploying it." Redeploy replaces the container, rotates nothing unless asked (the key stays), and keeps the previous image for manual rollback (not exposed in the UI).
- **Docker socket safety:**
  - Mounted in compose for local use only, with a comment.
  - If the socket is missing, preview and deploy return 503 "Zerolag can't start agents here — Docker isn't available to the API."
  - Tests never need a real Docker daemon except opt-in `-m docker` tests.
- **No real model calls in default tests.** Opt-in live test: deploy the refund agent, call REST, MCP (list tools + call) and A2A.

## Review Focus

1. **Another user's agent:** preview/deploy routes for someone else's project → 404. The public proxy only reaches deployed agents (by slug), and the agent key is required by the agent itself. Tests: Tasks 3 and 5.
2. **Container leak:** preview containers are stopped when idle, on project delete (n/a yet), and on API startup (orphaned `zl-preview-*` are removed). Redeploy removes the old deployed container. Tests: Tasks 1 and 3.
3. **A deploy while one is running, or a double click:** a per-project lock → 409. Test: Task 5.
4. **MCP streaming through the proxy:** SSE responses aren't buffered, and `Mcp-Session-Id` round-trips. Test: Task 5 (a fake agent ASGI app behind the proxy) + the live test.
5. **Secrets:** the deployed `AGENT_API_KEY` is shown once, and only its hash is stored. Agent model tokens are hidden from the dev token list. The preview key never reaches the browser. Tests: Tasks 3 and 5.

---

## File structure

```
services/zerolag/zerolag/runtime/__init__.py
services/zerolag/zerolag/runtime/target.py      DeployTarget protocol + LocalDocker (docker-py) + FakeTarget (tests)
services/zerolag/zerolag/runtime/images.py      build context (tar) from BuildFile rows; image tag
services/zerolag/zerolag/runtime/models.py      AgentRuntime ORM (slug, keys, container ids, status)
services/zerolag/zerolag/runtime/preview.py     start/stop/idle-reap preview; preview proxy routes
services/zerolag/zerolag/runtime/deploy.py      deploy/redeploy/undeploy; deploy routes; zip download
services/zerolag/zerolag/runtime/proxy.py       public /agents/<slug>/{path} streaming proxy
services/zerolag/migrations/versions/0008_agent_runtime.py
apps/studio/... Test tab (chat / io form), Deploy tab
docker-compose.yml  (socket mount, network name, env)
```

---

### Task 1: Runtime target and image build

**Files:**
- Create: `runtime/{__init__,target,images}.py`
- Modify: `services/zerolag/pyproject.toml` (`docker`), `config.py` (docker network, gateway URL, public base URL)
- Test: `tests/test_runtime_target.py` (fake), `tests/test_runtime_docker.py` (`@pytest.mark.docker`, opt-in through `ZEROLAG_DOCKER=1`)

**Interfaces:**
- `class DeployTarget(Protocol)`:
  - `async build(tag, files: dict[str,str]) -> str`
  - `async run(name, image, env, labels, role) -> str`, returning the container id
  - `async stop(name)`
  - `async remove(name)`
  - `async status(name) -> "running"|"exited"|"missing"`
  - `async url(name) -> str`, giving `http://<name>:8000` on the network
  - `async remove_orphans(role, keep: set[str])`
- `LocalDocker` implements it with docker-py, called through `asyncio.to_thread`. It applies the limits and labels from Global Constraints, and filters every list by `zerolag.managed=true`.
- `FakeTarget` keeps state in memory for tests. `url()` returns an address served by an in-process ASGI app the test supplies.
- `images.context(files) -> bytes` is a tar of the package files; the Dockerfile is the package's own.
- `app.state.target` is set in `create_app` (`target=` injectable; default `LocalDocker` when the socket exists, else an `Unavailable` target that raises `RuntimeUnavailable`).
- [ ] **Step 1: Write failing tests.**
  - The fake target lifecycle.
  - The tar context holds every file.
  - Labels and limits are passed (assert the docker-py call args with a stubbed client).
  - `remove_orphans` touches only labelled containers of that role.
  - Unavailable → `RuntimeUnavailable`.
  - Opt-in docker test: build the rendered refund package and run it; `/health` is 200 from inside the network (via `docker exec` curl or the API container), then clean up.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the suite and ruff.** The controller runs the opt-in docker test once.
- [ ] **Step 4: Commit** `feat(runtime): Docker deploy target and agent image builds`.

### Task 2: Agent runtime storage

**Files:**
- Create: `runtime/models.py`, `migrations/versions/0008_agent_runtime.py`
- Modify: `db.py` (import), `proxy/token_routes.py` (hide `agent` tokens if not already)

**Interfaces:**
- `AgentRuntime`:
  - `id` (`agt_`), `project_id` (unique), `owner_id`
  - `slug` (unique, nullable until first deploy)
  - `deployed_build_id`, `deployed_container`, `deployed_status: none|deploying|running|stopped|failed`
  - `agent_key_hash`, `agent_token_id` (FK model_tokens)
  - `deployed_at`, `last_error`
  - `preview_container`, `preview_started_at`, `preview_last_used_at`
- `slugify(name, taken: set[str]) -> str`.
- [ ] **Step 1: Write failing tests.** Slug rules (`-2` suffix, max 40 chars); the migration drift test; agent tokens hidden from the dev list.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the suite and ruff.**
- [ ] **Step 4: Commit** `feat(runtime): agent runtime records and slugs`.

### Task 3: Preview container and preview API

**Files:**
- Create: `runtime/preview.py`
- Modify: `app.py` (router, startup orphan sweep, idle reaper task)
- Test: `tests/test_runtime_preview.py`

**Interfaces:**
- `POST /api/projects/{id}/preview` → `{status: "starting"|"running", expiresAt}`.
  - It needs a `ready` project, else 409 "Build and test the agent before trying it."
  - It builds (or reuses) the image for the latest ready build, issues a preview token, generates the preview key (in memory, `app.state.preview_keys[project_id]`), runs `zl-preview-<slug or project id>`, and waits for `/health` (≤ 60 s).
  - Idempotent while running.
- `DELETE /api/projects/{id}/preview` → stops it and revokes the token.
- `POST /api/projects/{id}/preview/runs {input}`, `POST …/preview/conversations`, `POST …/preview/conversations/{cid}/messages {message}` and `GET …/preview/runs/{rid}`:
  - These proxy to the container with the in-memory key, and update `preview_last_used_at`.
  - Not running → 409 "Start a test session first."
- Idle reaper: every 60 s, stop previews idle > 30 min or older than 15 min (the token lifetime), and revoke their tokens.
- Startup: `remove_orphans("preview", keep=set())`, and revoke unrevoked preview tokens (already done by Plan 3's sweep).
- Everything is owner-scoped. Another user → 404 (Review Focus 1).
- [ ] **Step 1: Write failing tests** with FakeTarget + an in-process rendered agent app as the container (reuse Plan 3 runner helpers to import the package):
  - Start, then a run proxied with the key injected (the agent sees the right bearer; the browser response has no key).
  - Chat conversation flow.
  - Not ready → 409.
  - Idle reap stops and revokes.
  - Orphan sweep at startup.
  - Another user → 404.
  - Runtime unavailable → 503 message.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the suite and ruff.**
- [ ] **Step 4: Commit** `feat(runtime): preview containers for the Test tab`.

### Task 4: App — Test tab

**Files:**
- Modify: `app/(studio)/agents/[id]/test/page.tsx` (real projects), `lib/data/` (preview calls), the mock/e2e harness
- Test: `e2e/test-tab.spec.ts`

**Interfaces:**
- For a Ready real project, the Test tab shows "Start a test session" → POST preview, with a "Starting your agent…" state, then the playground:
  - `chat` template: a chat with the agent: messages, a Thinking… state, and errors.
  - `io` template: an input box (and JSON output rendered when JSON), with run details (status, latency, tokens).
- The test cases from the build are shown beside it with their stored results. Rerunning them from the Test tab comes later.
- "End session" stops it. When it expires: "Your test session ended — start again."
- No key is ever visible.
- Not-ready projects keep the existing placeholder.
- E2E uses the API on 8100 with a FakeTarget-like test mode: `ZEROLAG_RUNTIME=inprocess` runs the rendered agent in-process instead of Docker. Add that mode to `create_app` for e2e only. The mock Anthropic answers the agent's calls.
- [ ] **Step 1: Write failing e2e.**
  - Ready agent → start → chat two turns → replies shown.
  - The io agent form.
  - End session.
  - Not-ready shows the placeholder.
  - Axe in both themes.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the full Playwright suite (3 projects), lint, typecheck and vitest.**
- [ ] **Step 4: Commit** `feat(studio): Test tab talks to the real agent`.

### Task 5: Deploy, public agent proxy, zip download

**Files:**
- Create: `runtime/deploy.py`, `runtime/proxy.py`
- Modify: `app.py`
- Test: `tests/test_runtime_deploy.py`, `tests/test_agent_proxy.py`

**Interfaces:**
- `POST /api/projects/{id}/deploy`:
  - Needs a ready project. Takes the per-project lock (409 "Zerolag is already deploying this agent.").
  - Assigns a slug on first deploy, builds the image, and issues (or keeps) an `agent` token with `agent_id`.
  - Generates `AGENT_API_KEY` on first deploy, or when `{rotateKey: true}`.
  - Runs `zl-deployed-<slug>` (replacing any previous one), waits for health, and sets status `running`.
  - Returns `{slug, status, endpoints: {rest, mcp, a2aCard, a2a}, apiKey?: str (only when newly generated), deployedAt}`.
- `GET /api/projects/{id}/deployment` → the same, without the key.
- `POST /api/projects/{id}/undeploy` stops and removes the container, revokes the agent token, and sets status `stopped`.
- `GET /api/projects/{id}/package.zip` → the latest ready build's files as a zip (owner-scoped).
- Public proxy `/agents/{slug}/{path:path}` follows Global Constraints exactly: streaming, header allowlist, 1 MB body cap, 120 s timeout, and the 404/503 messages. Mounted outside `/api` with no cookie auth.
- Startup: deployed containers whose record says `running` are left alone. If one is missing, status becomes `failed` with "The agent stopped — deploy again."
- [ ] **Step 1: Write failing tests** (FakeTarget + in-process agent app):
  - Deploy → key shown once (the second GET has none).
  - REST via the proxy with the key → 200 run; without the key → 401 from the agent.
  - **MCP via the proxy**: SDK client over streamable HTTP through `/agents/<slug>/mcp` lists the tool and calls it (Review Focus 4).
  - The A2A card via the proxy has url = PUBLIC_URL.
  - Redeploy replaces the container (the old one is removed) and keeps the key.
  - Rotate the key.
  - Undeploy → 404 via the proxy.
  - Double deploy → 409 (Review Focus 3).
  - Another user → 404 on the deploy routes (Review Focus 1).
  - Body > 1 MB → 413.
  - Agent tokens hidden from the dev list.
  - The zip contains the package files and no secrets.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the suite and ruff.**
- [ ] **Step 4: Commit** `feat(runtime): deploy agents with REST, MCP and A2A behind Zerolag`.

### Task 6: App — Deploy tab

**Files:**
- Modify: `app/(studio)/agents/[id]/deploy/page.tsx` (real projects), `lib/data/`
- Test: `e2e/deploy-tab.spec.ts`

**Interfaces:**
- **Ready, not deployed:** "Deploy" (primary), with a short line on what you get.
- **Deploying:** progress.
- **Running:**
  - the status chip and endpoints (REST `…/v1/runs`, MCP `…/mcp`, A2A card `…/.well-known/agent-card.json`, A2A `…/a2a`), each with a copy button;
  - copyable snippets: `curl` for REST, an MCP client config JSON, and an A2A card fetch;
  - "Redeploy", "Rotate key" (confirm), "Stop" (confirm), and "Download package".
- **The API key** appears once in a dialog ("Copy it now — you won't see it again"). Afterwards it shows as `zla_…` masked with "Rotate key".
- **Stopped or failed:** a plain message and "Deploy again".
- The Agents list chip shows "Live" for running deployments.
- [ ] **Step 1: Write failing e2e.** Deploy → key dialog → endpoints → a curl from the test via the API proxy works with that key → stop → the endpoint gives 404. Axe.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Run the full suite, lint and typecheck.**
- [ ] **Step 4: Commit** `feat(studio): Deploy tab with REST, MCP and A2A`.

### Task 7: Compose, live smoke, docs

**Files:**
- Modify: `docker-compose.yml`:
  - api mounts `/var/run/docker.sock` (comment: local only, root-equivalent)
  - the network name is explicit: `zerolag_default`
  - env `ZEROLAG_DOCKER_NETWORK`, `ZEROLAG_AGENT_GATEWAY_URL`, `ZEROLAG_PUBLIC_BASE_URL`
- Modify: `services/zerolag/Dockerfile`. It needs only the docker SDK; it talks to the socket and needs no docker CLI. Check that the container user can read the socket: `group_add` the socket's gid via `DOCKER_GID` env, or run as root with a documented ruling.
- Modify: `tests/test_live.py`, READMEs

- [ ] **Step 1: Add the live test** `test_live_deploy_refund_agent` (`@pytest.mark.live` + docker): build the refund agent → deploy through the real Docker → REST run → MCP list+call → A2A card → undeploy. Spend < $0.25.
- [ ] **Step 2: Bring the stack up** with `docker compose -p zerolag up -d --build`, then check:
  - the api can list its labelled containers;
  - the full flow via :3000/:8000 with curl.
- [ ] **Step 3: Update the READMEs:**
  - the socket warning;
  - how to test and deploy;
  - calling an agent with curl, an MCP client and A2A.
- [ ] **Step 4: Run all suites plus the fresh-clone gate.** The controller runs the live test once.
- [ ] **Step 5: Commit** `chore: Docker socket for local agent runtime; deploy docs; live deploy test`.

## Done when

- All suites pass, the fresh-clone gate passes, and the live deploy test passes once.
- At :3000, a person can open a Ready agent → Test tab → chat with it → Deploy → copy the key → `curl` the REST endpoint, connect an MCP client, fetch the A2A card → Stop.
