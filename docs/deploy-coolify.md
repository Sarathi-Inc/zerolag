# Deploy Zerolag on Coolify

Most people run Zerolag on their own machine (see "Run locally" in the [README](../README.md)).
This page is for a hosted, invite-only Zerolag on a server you control, with
[Coolify](https://coolify.io).

`docker-compose.coolify.yml` is the hosted stack: no host ports, no `.env` file, a generated
Postgres password, secure cookies.

> **Change the addresses first.** The file names the maintainers' own addresses
> (`api.zerolag.sh` for `ZEROLAG_PUBLIC_BASE_URL`, and `zerolag.sh` as the default
> `ZEROLAG_STUDIO_BASE_URL`). Replace them with your own domains before deploying.

> **The Docker socket.** Like the local stack, this one mounts the Docker socket so the API can
> retire the old agent containers still awaiting their move. Access to it is root-equivalent on the server: run it only on a server
> dedicated to Zerolag, and keep sign-up invite-only.

## One API process

Run exactly one API container: no replicas and no rolling updates. Agents run inside the API,
and its startup sweeps Try and check rows and resumes tasks, which a second process would race.
A redeploy stops the old container and starts the new one; running task steps get a short
grace period first. At SIGTERM the API at once refuses new tasks, ends open event streams
(clients reconnect with their last event id) and starts no new step. Then uvicorn waits for the
remaining open requests (at most `--timeout-graceful-shutdown 20`, usually a moment), the API
gives running task steps `ZEROLAG_TASK_DRAIN_S` (15 s) to finish, but never past 30 s after
SIGTERM (the drain is measured from the signal, so a long wait by uvicorn shortens it), and
DBOS and the other workers stop. These stages run one after the other, so the container's
`stop_grace_period` (45 s in the compose file) must exceed their sum: at worst uvicorn's 20 s
plus the drain's remaining 10 s (30 s after SIGTERM), plus up to 15 s for DBOS and the
closers. If you raise uvicorn's wait or the drain, raise the grace period too; unfinished
tasks resume at the next start. The API's database
pool is `ZEROLAG_DB_POOL_SIZE` (20) plus `ZEROLAG_DB_MAX_OVERFLOW` (20): keep Postgres's
`max_connections` above 40 plus the Assistant's own.

## Variables

Coolify must have these variables:

- `SERVICE_PASSWORD_POSTGRES` (Coolify generates it)
- `ZEROLAG_ADMIN_EMAILS` (required: comma-separated founding admins; without it, sign-up would
  be open)
- `ZEROLAG_ADMIN_CONTACT_EMAIL` (optional; blank = the first founding admin),
  `ZEROLAG_DEFAULT_MONTHLY_CAP_USD` (optional; blank = no monthly limit)
- `ZEROLAG_SIGNUP_EMAILS` (optional: seeds the invite list once per address at startup)
- `DOCKER_GID` (required: the Docker socket's group id on the host,
  `stat -c %g /var/run/docker.sock`)
- `ZEROLAG_SECRET_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `ZEROLAG_BUILDER_MODEL`,
  `TAVILY_API_KEY`, `ZEROLAG_DEFAULT_DAILY_CAP_USD`, `COMPOSIO_API_KEY`, `BROWSERBASE_API_KEY`,
  `BROWSERBASE_PROJECT_ID`, `SEARXNG_SECRET`
- `ZEROLAG_STUDIO_BASE_URL` (the Studio's public address, where app-connection callbacks
  return)
- `ZEROLAG_API_IMAGE` (optional: a local image to read an old agent's data volume through when
  that agent's own images are gone; blank = the API container's own image, found by its
  hostname, so set it if the API container's hostname isn't its id; it isn't in
  `docker-compose.coolify.yml`, so add a line there to pass it)

Only the variables listed in `docker-compose.coolify.yml` reach the API; add a line there to pass
another one.

## Domains and sign-in

The Studio can answer on several domains (Coolify's domain field takes a comma-separated list).
Sign-in cookies belong to one domain, so set `ZEROLAG_STUDIO_BASE_URL` to the one people use.

When you move the API to a new domain, keep the old one on the API as well for a while:
deployed agents' links, MCP and personal-token setups in people's AI tools, and outside
webhooks all point at the old address. In Coolify, give every domain its port
(`https://api.example.com:8000`); a domain without one gets no route and answers 503.

To invite someone, use Settings, Admin in the Studio (see "Admins, invites and limits" in
[docs/guide.md](guide.md#admins-invites-and-limits)); no restart needed.

## Moving agents into Zerolag (once)

Older agents still run on their own containers. Move them into Zerolag once, before the release
that removes Docker (plan 3b). Do it from the Studio, in this order:

1. Deploy this release (and plan 2's, already on `main`).
2. Turn off Coolify's auto-deploy for the app until the last step. Never redeploy or restart
   Zerolag while the admin page shows **Moving…**: a restart cuts the run short (the run ends
   "interrupted", and a half-moved agent is finished at the next start), but avoid it.
3. Take a Postgres backup (`pg_dump` of the `zerolag` database) before moving anything.
4. Open Settings, Admin, **Move agents into Zerolag**. Move **one chat agent** first, then check
   its runs, memory and key from outside (a call to `/agents/<slug>/…` with its old key).
5. Move **one task agent**. Tasks it is running get up to five minutes to finish; new tasks get
   "try again" during that time (a container that has stopped gets no wait: its unfinished
   tasks end interrupted). Check its key from outside, and that a webhook it sends after the
   move still verifies with its **old** webhook secret.
6. Choose **Move all**, then read the report (each agent's latest move, across every run). An
   agent that was skipped stays on its container; fix it (deploy a newer version, or deploy it
   from its page when its container is gone) and move it again. An agent reported "failed" with
   "its old key couldn't be kept" now runs inside Zerolag with a new key: rotate its key from the
   agent's page and hand the new key (and webhook secret, for a task agent) to the apps that use
   it. Every one must be moved before plan 3b.
7. Run the release check inside the API container:
   `python -m zerolag.agents.release_check` (the image has no `uv`). It reruns the moved agents'
   saved tests, metered like test runs, and asks first unless you pass `--yes`.
8. Take a second Postgres backup, then choose **Remove old storage** (Tidy) and confirm. Tidy
   deletes the old volumes and images and can't be undone.
9. Turn Coolify's auto-deploy back on.

`python -m zerolag.agents.migrate` prints the same report from the command line and exits 1 while
any agent is still served by a container. It must exit 0 before the release that removes Docker.
