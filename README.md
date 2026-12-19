<div align="center">

<img src="docs/assets/readme-banner.png" alt="Zerolag: self-improving AI employees. Your feedback becomes a saved test for future versions. Open source, self-hosted." width="100%">

**AI employees you can actually depend on.**

Describe the job in plain words. Zerolag plans it with you, writes it as real code, tests it and
puts it to work, and nothing gets sent, changed or paid for without your OK.

[Run locally](#run-locally) · [How it works](docs/guide.md) · [What it can build](#what-zerolag-can-build)

</div>

https://github.com/user-attachments/assets/25418e48-edc1-414f-b3c4-356f0679b0c4

## Why Zerolag

- **Hire by describing.** Say what the job is, approve the plan, and your AI employee is live. No
  code to write, nothing to deploy by hand.
- **It asks before it acts.** AI employees work in your apps (Gmail, Slack, Drive…) and in a web
  browser, on a schedule or when new email arrives, and stop for your approval before they send,
  change or pay for anything.
- **Hand anything to Delegate.** One sentence, and Delegate passes the task to the right AI
  employee, with every hand-off traced, including its time and cost.
- **It gets better at the job.** AI employees remember you, learn from your feedback and release an
  improvement only when it passes your saved tests, with one-click revert.
- **You own the agents you build.** Chat agents, input → output agents and long tasks are code in
  their own container, with a REST API, an MCP server and an A2A agent card, and they keep working
  without Zerolag.

## How it works

1. **Describe it.** "Every weekday at 9am, research the top AI-agent news and post a short brief to
   our Team Board."
2. **Approve the plan.** Zerolag checks your connected apps and drafts the job, the schedule and the
   rules, such as "posting waits for your approval".
3. **It's live.** The routine runs every weekday on its own. You can run it now, approve what it
   wants to post and see a source for every story.

Everything runs on your machine with Docker Compose: Postgres, the Zerolag API, the Studio web
app and SearXNG (web search). Model calls go to Anthropic (and optionally OpenAI) through
Zerolag's own metered gateway, with a daily spending cap. Apache 2.0 licensed.

If Zerolag looks useful, star the repo; it helps others find it.

## Run locally

You need Docker and an Anthropic API key.

```bash
git clone https://github.com/Sarathi-Inc/zerolag.git && cd zerolag
cp .env.example .env
```

Edit `.env`:

- `ANTHROPIC_API_KEY`: required.
- `ZEROLAG_SECRET_KEY`: strongly recommended (Delegate, saved tests, feedback and
  self-improvement are off without it). Generate one with
  `openssl rand -base64 32 | tr '+/' '-_'` and keep it.
- Optional: `OPENAI_API_KEY`, `TAVILY_API_KEY` (paid search fallback), `COMPOSIO_API_KEY` (app
  connections), `BROWSERBASE_API_KEY` and `BROWSERBASE_PROJECT_ID` (browser use).

```bash
# Linux only: let the API reach the Docker socket (Docker Desktop needs nothing)
export DOCKER_GID=$(stat -c %g /var/run/docker.sock)

docker compose -p zerolag up -d --build     # Postgres, API (:8000), Studio (:3000), SearXNG
```

Open http://localhost:3000 and sign up. The first build takes several minutes. API docs are at
http://localhost:8000/docs.

- **Spending:** every model call counts toward a daily cap per account (default $20,
  `ZEROLAG_DEFAULT_DAILY_CAP_USD`).
- **Admins:** put your email in `ZEROLAG_ADMIN_EMAILS` to get invites, limits and accounts in
  Settings. Until it (or `ZEROLAG_SIGNUP_EMAILS`) is set, anyone who can reach the Studio can sign up.
- **Update:** `git pull && docker compose -p zerolag up -d --build`.
- **Stop:** `docker compose -p zerolag down` (stop deployed agents first if you add `-v`).

> **Local use only.** The compose file mounts the Docker socket so Zerolag can start agent
> containers, which is root-equivalent access. Never reuse it on a shared server; for a hosted,
> invite-only setup see [docs/deploy-coolify.md](docs/deploy-coolify.md).

## Call a deployed agent

```bash
curl -s http://localhost:8000/agents/<slug>/v1/runs \
  -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"input": "Can I return an unused item?"}'
```

The same agent answers over MCP at `/agents/<slug>/mcp` and A2A at `/agents/<slug>/a2a`.

## Build from your own AI tool

Claude Code, Cursor or any MCP client can build, test, deploy and run your AI employees for you.

1. **Make a token** in Settings, then Personal access. Give it only the permissions the work
   needs. It is shown once.
2. **Give your AI tool** Zerolag's API address as `ZEROLAG_API` (`http://localhost:8000` here,
   or your own install's) and the token as `ZEROLAG_TOKEN`, both in its environment.
3. **Give it the skills:** `<api>/skills/zerolag-build/SKILL.md` (build and change agents),
   `<api>/skills/zerolag-connect/SKILL.md` (connect apps, and your own software calling agents)
   `<api>/skills/zerolag-operate/SKILL.md` (deploy, give tasks, ask Delegate, watch) and
   `<api>/skills/zerolag-company-setup/SKILL.md` (set up a whole firm, one AI employee at a time).
4. **Ask for what you want.** Risky steps, like deploying, wait for you in Zerolag (on by
   default), and connecting an app always does.

Quick start, for example with Claude Code. Make the token with `read`, `build`, `deploy`,
`admin` and `use` (add `approve` only if your own app will answer approvals), then:

```bash
export ZEROLAG_API=http://localhost:8000
export ZEROLAG_TOKEN=zlp_…   # paste your token; never commit it
claude
```

and give it this first message, with what you want at the end. The token stays in your shell;
never paste it into the message.

```text
You can use Zerolag through its API at $ZEROLAG_API with the token in $ZEROLAG_TOKEN.
Read these skills first and follow them:
- http://localhost:8000/skills/zerolag-build/SKILL.md
- http://localhost:8000/skills/zerolag-connect/SKILL.md
- http://localhost:8000/skills/zerolag-operate/SKILL.md
- http://localhost:8000/skills/zerolag-company-setup/SKILL.md

Then: Build an AI employee that answers our support inbox and asks me before it sends anything.
```

The public docs are in the Studio at `/docs`, with the same quick start filled in with your
install's addresses, the API and MCP reference, the skills, and how tokens are kept safe.

## What Zerolag can build

The same text as `GET /api/capabilities` (`services/zerolag/zerolag/builder/capabilities.py`):

- Chat agents and one-shot input → output agents, each driven by one prompt and a set of rules;
  and long research and batch tasks, up to 4 hours, with progress, stop and webhooks.
- Agents that search the web, read pages, fetch public data, calculate and know the date.
- Agents that answer from your documents and your company's knowledge, with page citations.
- AI employees that work on their own in your connected apps (Gmail, Slack, Drive…) and in a web
  browser, on a schedule or when new email arrives, and ask for your approval before they send,
  change or pay for anything.
- Every agent is tested against example cases from its plan before it's marked ready.
- Deployed agents get a REST API, an MCP server and an A2A agent card, behind an API key. AI
  employees can take tasks from your own software over a REST API, MCP or A2A, with their own
  keys, and your own AI tools reach them, and Delegate, through Zerolag's MCP server with a
  personal token.
- Every run is recorded with its cost.
- Memory: chat agents remember each of their users across conversations; AI employees and
  Delegate remember you.
- Learning from feedback (chat agents, io agents and AI employees): improved instructions are
  proposed from ratings and tested against saved cases.
- Self-evolving (Level 8): agents notice when they get worse, improve themselves within a daily
  budget and release a change only when it meets the release standard; they ask before each
  release until they earn Automatic, and roll back by themselves if live results get worse.
- Teams (Level 9): a lead AI employee that hands parts of its work to your other agents and AI
  employees, reusing the ones you have and building the missing ones.

Ask for more and the builder says "I can't build that yet". Not yet:

| Feature | Arrives in |
| --- | --- |
| Organisations, departments and sharing | Level 10 |
| Teams with agents outside Zerolag | a later release |
| Finding new skills on its own | a later release |
| Voice agents | a later release |

Levels 1–9 are built; the order and status of every level is in
[docs/agent-builder-capability-levels.md](docs/agent-builder-capability-levels.md).

## More

- [docs/guide.md](docs/guide.md): how everything works: building, testing and deploying agents,
  AI employees, outside access, memory, learning, self-improvement, teams, sharing and usage.
- [docs/develop.md](docs/develop.md): working on Zerolag's code: running from source, checks and
  tests, the model gateway, the tool gateway.
- [CONTRIBUTING.md](CONTRIBUTING.md): rules for pull requests.

The previous system (a declarative-spec agent platform) is archived at the tag
[`v1-spec-platform`](https://github.com/Sarathi-Inc/zerolag/tree/v1-spec-platform).
