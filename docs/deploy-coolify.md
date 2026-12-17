# Deploy Zerolag on Coolify

Most people run Zerolag on their own machine (see "Run locally" in the [README](../README.md)).
This page is for a hosted, invite-only Zerolag on a server you control, with
[Coolify](https://coolify.io).

`docker-compose.coolify.yml` is the hosted stack: no host ports, no `.env` file, a generated
Postgres password, secure cookies.

> **Change the addresses first.** The file names the maintainers' own addresses
> (`zerolag-api.apps.chittansh.com` for `ZEROLAG_PUBLIC_BASE_URL`, and
> `zerolag.apps.chittansh.com` as the default `ZEROLAG_STUDIO_BASE_URL`). Replace them with
> your own domains before deploying.

> **The Docker socket.** Like the local stack, this one mounts the Docker socket so the API can
> start agent containers. Access to it is root-equivalent on the server: run it only on a server
> dedicated to Zerolag, and keep sign-up invite-only.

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

Only the variables listed in `docker-compose.coolify.yml` reach the API; add a line there to pass
another one.

## Domains and sign-in

The Studio can answer on several domains (Coolify's domain field takes a comma-separated list).
Sign-in cookies belong to one domain, so set `ZEROLAG_STUDIO_BASE_URL` to the one people use.

To invite someone, use Settings, Admin in the Studio (see "Admins, invites and limits" in
[docs/guide.md](guide.md#admins-invites-and-limits)); no restart needed.
