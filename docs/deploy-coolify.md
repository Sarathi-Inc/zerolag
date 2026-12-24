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
grace period first. The compose file sets `stop_grace_period: 30s` on the API, uvicorn waits
20 s for open requests (`--timeout-graceful-shutdown 20`), and running task steps get
`ZEROLAG_TASK_DRAIN_S` (15 s) to finish; unfinished tasks resume at the next start. If you
change those, keep the container's grace period longer than the other two. The API's database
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
