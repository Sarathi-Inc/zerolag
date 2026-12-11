# Zerolag on Coolify — design

Date: 2026-12-11. Status: draft for approval.

## Intent

Run Zerolag on the user's own Coolify server (`coolify.chittansh.com`, Coolify 4.7.10),
built from the public GitHub repo `Sarathi-Inc/zerolag`, so it is reachable on the web
for the user and a small team. Only invited people can sign up.

## Decisions (made by the user)

- **Same server as Coolify.** The only server is the Coolify host (387 GB disk, 31 GB RAM,
  no swap). Zerolag mounts its Docker socket to start agent containers, which means a
  break-in through Zerolag's API controls the whole machine, Coolify included. Accepted,
  on the condition below.
- **Invite-only by email allowlist (option A).** A setting lists the emails allowed to sign
  up; everyone else is refused. Inviting someone = add their email in Coolify, restart the API.
  Rejected: a shared invite code (leaks let anyone in), an invite screen with admin roles
  (a project of its own).

## Goals

- Studio at `https://zerolag.apps.chittansh.com`, API and deployed agents at
  `https://zerolag-api.apps.chittansh.com` (my call: both under the server's wildcard
  domain, HTTPS from Coolify's Let's Encrypt).
- Sign-up refused for emails not on the list, with the plain sentence
  "Sign-up is by invitation only." Log-in for existing accounts unchanged.
- Everything else works as it does locally: builder, test previews, deploys, the Assistant,
  AI employees, routines, memory, feedback.

## Non-goals

- Admin screens, invite emails, roles.
- A second server, Kubernetes, scaling past one machine.
- Shrinking the API image (CPU-only PyTorch would save ~4 GB; disk is plentiful).
- Automatic deploys on push (Coolify pulls the public repo; deploys are started by hand
  or through its API).
- Database backups to outside storage (worth doing next; Postgres lives inside the compose
  stack, so Coolify's one-click database backups don't apply to it).

## Anti-goals

- Open sign-up on the hosted site, even for a moment. The hosted compose file refuses to
  start without the allowlist set.
- Any change to how the local stack works. `docker-compose.yml` and local sign-up stay as
  they are.
- Secrets in the repo or in images. Keys go only into Coolify's environment variables.

## Design

### Code change: the allowlist

- New setting `ZEROLAG_SIGNUP_EMAILS` (comma-separated). Empty = open sign-up, as today
  (local and tests). Set = only those emails (compared after the existing email
  normalisation) can sign up; others get 403 with "Sign-up is by invitation only."
- Studio's sign-up form shows that sentence the way it shows other sign-up errors. The
  landing and sign-in pages are otherwise unchanged.

### Hosted stack: `docker-compose.coolify.yml` (new file)

Same four services as local (`postgres`, `api`, `studio`, `searxng`) plus the
`zerolag_agents` network, with these differences:

- No host ports. Coolify's proxy routes the two domains to `studio:3000` and `api:8000`.
- Postgres password from a Coolify-generated secret, not `zerolag`. The API's database URL
  is built from it.
- Postgres init creates only `zerolag_dbos` (new `deploy/postgres/init.coolify.sql`); the
  test and eval databases are local-only.
- `ZEROLAG_PUBLIC_BASE_URL` / `ZEROLAG_STUDIO_BASE_URL` are the two https addresses,
  `ZEROLAG_COOKIE_SECURE=true`.
- `ZEROLAG_SIGNUP_EMAILS` required (`${ZEROLAG_SIGNUP_EMAILS:?…}`), so the stack does not
  start open.
- `DOCKER_GID` set to the server's docker socket group.
- The comment that says "never mount the socket in a hosted deployment" is replaced in this
  file by one recording the user's decision and its condition (invite-only).

### Coolify setup (through its API, after the code is merged and pushed)

- In "My first project" / production: a Docker Compose resource from the public repo,
  branch `main`, compose file `docker-compose.coolify.yml`.
- Environment variables: the keys from the local `.env` that the API reads (model
  providers, Composio, Browserbase, SearXNG secret), plus the allowlist. Values are sent
  only to the user's Coolify, never printed.
- Domains set on `studio` and `api`. Deploy, then watch the build log.

### Checks after deploy

- Both addresses answer over HTTPS; `/health` is ok; migrations reached head.
- Sign-up with a listed email works; an unlisted one gets the sentence.
- Build and deploy a small chat agent from the Studio, call it at its public URL.
- An AI employee job runs (DBOS database in use).

## Constraints

- Open-source, self-hostable pieces only (Coolify is the user's own self-hosted install).
- Models only through Zerolag's gateway; Opus and large-tier stay disabled.
- Never touch anything else on the server. Nothing else is there today.
- Commit and push only when the user asks; the Coolify resource is created only after the
  user approves the plan.

## Left to the builder / to check while building

- That Coolify keeps compose service names (`api`, `postgres`, `searxng`) resolvable inside
  the stack and lets the named `zerolag_agents` network be created with its label
  (Zerolag refuses an agents network it didn't make).
- Coolify's daily Docker cleanup (it is on, with force) may remove images of stopped agents;
  check that a redeploy rebuilds a missing image rather than failing, and note it if not.
- The exact Coolify API calls and magic variables for the generated Postgres password and
  per-service domains in 4.7.10.

## Changed after the first deploy (2026-12-11)

Coolify turns a bind-mounted repo file into an empty directory. SearXNG's settings are now
baked into a small image (`deploy/searxng/Dockerfile`), and the Postgres init script is gone:
DBOS creates its own `zerolag_dbos` database on first start (seen in the first deploy's logs).
