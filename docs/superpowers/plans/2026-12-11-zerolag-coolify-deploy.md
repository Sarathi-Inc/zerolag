# Zerolag on Coolify Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Invite-only sign-up plus a Coolify compose file, then Zerolag deployed on the user's Coolify server.

**Architecture:** A new setting `ZEROLAG_SIGNUP_EMAILS` gates `POST /api/auth/signup`. A second compose file, `docker-compose.coolify.yml`, runs the same four services for Coolify with hosted settings and refuses to start without the allowlist. Task 3 is operations, not code: it creates and deploys the Coolify resource through Coolify's API after Tasks 1–2 are merged and pushed.

**Tech Stack:** FastAPI, pydantic-settings, pytest; Next.js/vitest; Docker Compose; Coolify 4.7.10 API.

**Spec:** `docs/superpowers/specs/2026-12-11-zerolag-coolify-deploy-design.md`

## Global Constraints

- Refusal sentence, exact: `Sign-up is by invitation only.` (HTTP 403).
- `ZEROLAG_SIGNUP_EMAILS` empty = open sign-up (local, tests). The local `docker-compose.yml` is not changed.
- Studio domain `https://zerolag.apps.chittansh.com`; API and agents `https://zerolag-api.apps.chittansh.com`.
- Hosted Postgres image `pgvector/pgvector:pg17`; hosted init creates only `zerolag_dbos`.
- No secrets in the repo, images, logs or chat output. Keys are sent only to the user's Coolify.
- Never touch anything on the server that is not this stack. Never use the default kubectl context.
- Commit only inside the task worktree; merge to `main` locally; push and the Coolify deploy happen only when the user says so.

## Review Focus

1. Allowlist written with spaces, capitals or a trailing comma (`" Bob@X.com, ,"`) — the person on it can still sign up; an empty entry never matches anything.
2. Allowlist set, unlisted email that already has an account — still 403, not 409 (do not reveal which emails have accounts).
3. Log-in of an existing account whose email is not on the list — works (the list only gates sign-up).
4. Hosted compose with `ZEROLAG_SIGNUP_EMAILS` unset — `docker compose config` fails rather than starting open.
5. Agents network created by the hosted stack carries the `zerolag.managed: "true"` label — otherwise every deploy fails with "wasn't made by Zerolag".

---

### Task 1: Invite-only sign-up

**Files:**
- Modify: `services/zerolag/zerolag/config.py` (new field near `cookie_secure`)
- Modify: `services/zerolag/zerolag/accounts/service.py` (`signup`)
- Modify: `services/zerolag/zerolag/accounts/routes.py` (`signup` route)
- Modify: `apps/studio/lib/data/auth.ts` (`AUTH_ERRORS`, `authMessage`)
- Modify: `.env.example` (commented `# ZEROLAG_SIGNUP_EMAILS=` with one line of explanation)
- Test: `services/zerolag/tests/test_auth.py`, `apps/studio/tests/auth-message.test.ts` (new)

**Interfaces:**
- Produces: `Settings.signup_emails: str = ""`; `Settings.signup_allowed(email: str) -> bool` (True when the list is empty, else whether the normalised email is in it); `service.InviteOnly(Exception)`; `service.signup(db, settings, email, password) -> User` raises `InviteOnly` before touching the database.

- [ ] **Step 1: Write the failing service tests** in `test_auth.py`, using a settings copy `settings.model_copy(update={"signup_emails": " Bob@Example.com, ,carol@example.com "})` passed to a fresh `create_app` (follow the `app` fixture in `tests/conftest.py`):
  - `test_signup_allowlist_lets_listed_email_in`: `bob@example.com` → 201.
  - `test_signup_allowlist_refuses_others`: `alice@example.com` → 403, body `{"detail": "Sign-up is by invitation only."}`, and no `User` row exists.
  - `test_signup_allowlist_refuses_existing_unlisted_email_with_403`: create alice with the open app, then sign up alice on the allowlisted app → 403 (not 409).
  - `test_login_not_gated_by_allowlist`: alice created on the open app logs in on the allowlisted app → 200.
  - `test_settings_signup_allowed`: unit test of `Settings.signup_allowed` — empty list allows `x@y.com`; the list above allows `BOB@example.com `, refuses `""` and `alice@example.com`.
- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_auth.py -q` — expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Field comment: "Comma-separated emails allowed to sign up; empty = anyone (local use). The hosted stack requires it." `signup_allowed` normalises with `accounts.service.normalize_email`'s rule (strip + lower; import-free copy is fine to avoid a cycle) and drops empty entries. Route maps `InviteOnly` → `HTTPException(403, "Sign-up is by invitation only.")`; the route passes `request.app.state.settings`.
- [ ] **Step 4: Run** the same command — expected: all pass.
- [ ] **Step 5: Studio.** Add `AUTH_ERRORS.inviteOnly = "Sign-up is by invitation only."` and map status 403 in `authMessage`. Test `apps/studio/tests/auth-message.test.ts`: `authMessage(new ApiError(403, …))` returns the sentence (build the `ApiError` the way `tests/error-message.test.ts` does). Run `cd apps/studio && npx vitest run tests/auth-message.test.ts` — PASS.
- [ ] **Step 6: Run** `scripts/check` — expected: passes apart from the 3 known `test_replay_corpus` failures.
- [ ] **Step 7: Commit** `feat(accounts): invite-only sign-up with ZEROLAG_SIGNUP_EMAILS`.

### Task 2: Hosted compose file for Coolify

**Files:**
- Create: `docker-compose.coolify.yml`
- Create: `deploy/postgres/init.coolify.sql` (only `CREATE DATABASE zerolag_dbos;`)
- Modify: `README.md` (short "Deploy on Coolify" section: the file, the required variables, how to invite someone)
- Test: `services/zerolag/tests/test_coolify_compose.py` (new)

**Interfaces:**
- Consumes: `ZEROLAG_SIGNUP_EMAILS` (Task 1).
- Produces: compose services `postgres`, `api`, `studio`, `searxng`; network `zerolag_agents`; variables Coolify must supply: `SERVICE_PASSWORD_POSTGRES` (Coolify magic variable, generated), `ZEROLAG_SIGNUP_EMAILS`, `DOCKER_GID`, `ZEROLAG_SECRET_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `ZEROLAG_BUILDER_MODEL`, `COMPOSIO_API_KEY`, `BROWSERBASE_API_KEY`, `BROWSERBASE_PROJECT_ID`, `SEARXNG_SECRET`.

- [ ] **Step 1: Write the failing test** that loads the YAML with `yaml.safe_load` (repo root resolved from the test file) and asserts:
  - `test_no_host_ports`: no service has a `ports` key.
  - `test_api_hosted_settings`: api environment has `ZEROLAG_COOKIE_SECURE: "true"`, `ZEROLAG_PUBLIC_BASE_URL: https://zerolag-api.apps.chittansh.com`, `ZEROLAG_STUDIO_BASE_URL: https://zerolag.apps.chittansh.com`, `ZEROLAG_RUNTIME: docker`, `ZEROLAG_DOCKER_NETWORK: zerolag_agents`, and `ZEROLAG_SIGNUP_EMAILS` is a `${ZEROLAG_SIGNUP_EMAILS:?...}` reference.
  - `test_no_default_password`: the text `zerolag:zerolag@` and `POSTGRES_PASSWORD: zerolag` do not appear; the database URL uses `${SERVICE_PASSWORD_POSTGRES}`.
  - `test_agents_network_labelled`: networks `agents.name == "zerolag_agents"` and its labels include `zerolag.managed: "true"`.
  - `test_postgres_image_and_init`: image `pgvector/pgvector:pg17`; init mount is `./deploy/postgres/init.coolify.sql`, whose only statement creates `zerolag_dbos`.
  - `test_no_env_file`: no service uses `env_file` (Coolify supplies variables).
- [ ] **Step 2: Run** `uv run pytest tests/test_coolify_compose.py -q` — FAIL (file missing).
- [ ] **Step 3: Write the file.** Start from `docker-compose.yml`. Keep build contexts, healthchecks, volumes, `group_add: ["${DOCKER_GID:?set to the docker socket's group id}"]`, searxng entrypoint, studio `API_URL: http://api:8000`. Replace the socket warning comment with: the socket is mounted on the user's own Coolify host by decision of 2026-12-11, on condition that sign-up stays invite-only. Do not set `container_name` (Coolify names containers).
- [ ] **Step 4: Run** the test — PASS. Then `ZEROLAG_SIGNUP_EMAILS= docker compose -f docker-compose.coolify.yml config >/dev/null` — expected: fails naming `ZEROLAG_SIGNUP_EMAILS`; with dummy values for all required variables it succeeds. Do not `up` this file locally.
- [ ] **Step 5: Run** `scripts/check py` — passes apart from the 3 known failures.
- [ ] **Step 6: Commit** `feat(deploy): docker-compose.coolify.yml for a hosted, invite-only stack`.

Merge to `main` locally after the whole-branch review. **Stop and ask the user before pushing.**

### Task 3: Deploy on Coolify (operations, run by the main session after the push)

No product code. Coolify calls go through the scratchpad helper that reads `COOLIFY_URL` / `COOLIFY_API_KEY` from `.env` without printing them. Responses are filtered so no secret field is printed.

- [ ] **Step 1: Inputs from the user.** The invite emails, and the docker socket group from the server terminal: `stat -c %g /var/run/docker.sock`.
- [ ] **Step 2: Create the resource.** Coolify API `POST /api/v1/applications/public` (build pack `dockercompose`, repo `https://github.com/Sarathi-Inc/zerolag`, branch `main`, `docker_compose_location: /docker-compose.coolify.yml`, project `dug4erf6jyqmuxd3myz08olo`, environment `production`, server `fzpohj8paylt5lw35kflg4q0`, `instant_deploy: false`). Check the exact fields against the 4.7.10 API docs first.
- [ ] **Step 3: Domains.** `studio` → `https://zerolag.apps.chittansh.com`, `api` → `https://zerolag-api.apps.chittansh.com` (the application's `docker_compose_domains`).
- [ ] **Step 4: Variables.** Send each key listed in Task 2's Interfaces from `.env`, except: a newly generated Fernet key for `ZEROLAG_SECRET_KEY` (fresh database, nothing to decrypt), a random `SEARXNG_SECRET`, and `ZEROLAG_SIGNUP_EMAILS` / `DOCKER_GID` from Step 1. Never send `COOLIFY_*`.
- [ ] **Step 5: Deploy** and follow the deployment log until it finishes. The API image is ~14 GB; expect a long first build.
- [ ] **Step 6: Checks** (report each with its evidence):
  - `https://zerolag-api.apps.chittansh.com/health` → 200; API log shows alembic reached `0033`.
  - Sign-up with an unlisted address → 403 with the sentence; with a listed one → 201.
  - Build and deploy a small chat agent in the Studio; call it at its public URL.
  - Run one AI employee job to the end (DBOS database in use).
  - Coolify's Docker cleanup: stop a preview, note whether its image survives the next cleanup or whether a redeploy rebuilds it; record the finding in the README section.
- [ ] **Step 7:** Update the memory file for this project with the deployed addresses and the Coolify resource id.
