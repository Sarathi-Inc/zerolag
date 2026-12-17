# Zerolag

Zerolag is a coding agent that builds AI agents as code and deploys them. You describe an agent
in chat; Zerolag plans it with you, writes it, tests it and runs it as a container with its own
REST API, MCP server and A2A agent card, which keeps working without Zerolag. It also runs AI
employees that use your apps and a browser, remember you, and learn from feedback.

Everything runs on your machine: Postgres, the Zerolag API, the Studio web app and SearXNG
(web search), started with Docker Compose. Model calls go to Anthropic (and optionally OpenAI)
through Zerolag's own metered gateway.

## Run locally

You need Docker (Docker Desktop on macOS or Windows, or Docker Engine with Compose on Linux) and
an Anthropic API key. Nothing else is installed on your machine.

```bash
git clone https://github.com/Sarathi-Inc/zerolag.git && cd zerolag
cp .env.example .env
```

Edit `.env`:

- `ANTHROPIC_API_KEY`: required. The builder uses Claude Sonnet.
- `ZEROLAG_SECRET_KEY`: strongly recommended. Delegate, saved tests, feedback, custom
  connections and the self-improvement loop are off without it. Generate one with
  `openssl rand -base64 32 | tr '+/' '-_'` (a Fernet key; the Python one-liner in `.env.example`
  works too). Keep it: data sealed with it can't be read with a different key.
- Optional: `OPENAI_API_KEY` (OpenAI models), `TAVILY_API_KEY` (paid search fallback),
  `COMPOSIO_API_KEY` (app connections), `BROWSERBASE_API_KEY` and `BROWSERBASE_PROJECT_ID`
  (browser use). App connections and browser use are hidden while their keys are empty.

Then start it:

```bash
# Linux only: let the API reach the Docker socket (Docker Desktop needs nothing)
export DOCKER_GID=$(stat -c %g /var/run/docker.sock)

docker compose -p zerolag up -d --build     # Postgres, API (:8000), Studio (:3000), SearXNG
curl localhost:8000/health                  # {"status":"ok"}
```

Open http://localhost:3000 and sign up. Sign-up is open to anyone who can reach the Studio
until you set `ZEROLAG_ADMIN_EMAILS` or `ZEROLAG_SIGNUP_EMAILS`; then only those addresses and
people you invite can sign up. The first build of the images takes several minutes, and the
API downloads its document and search models on first start. The API container applies
database migrations on start. Interactive API docs: http://localhost:8000/docs.

- **Spending:** every model call counts toward a daily cap per account,
  `ZEROLAG_DEFAULT_DAILY_CAP_USD` (default $20). Usage shows what you've spent.
- **Admin page:** put your email in `ZEROLAG_ADMIN_EMAILS` to get Settings, Admin (invites,
  limits, accounts). See "Admins, invites and limits".
- **Update:** `git pull && docker compose -p zerolag up -d --build`.
- **Stop:** `docker compose -p zerolag down`. Add `-v` to also delete the database, but stop your
  deployed agents first (see "Test and deploy an agent").

`.env` is read at run time and never copied into an image. To work on Zerolag's own code, see
"Develop" below and [CONTRIBUTING.md](CONTRIBUTING.md).

The compose stack mounts the Docker socket so Zerolag can start agent containers. That is fine
on your own machine and never fine on a shared server; see the warning under "Test and deploy an
agent". A hosted, invite-only setup is described in [docs/deploy-coolify.md](docs/deploy-coolify.md).

The previous system (a declarative-spec agent platform, phases 1–18) is archived at the tag
[`v1-spec-platform`](https://github.com/Sarathi-Inc/zerolag/tree/v1-spec-platform).

## Studio (the web app)

The web app in `apps/studio` (Next.js). It only calls relative `/api/*` URLs; Next rewrites
them to the Zerolag API (`API_URL`, default `http://localhost:8000`; in Docker `http://api:8000`,
baked in at build time), so the session cookie stays same-origin.

### Try the real builder

With `ANTHROPIC_API_KEY` in `.env` and the stack running:

1. Sign up at http://localhost:3000/sign-up.
2. On Home, describe an agent (or pick a template), e.g. "Build an agent that answers
   questions about our refund policy: 30 days, unused items, receipt needed."
3. The builder (Claude Sonnet, through Zerolag's metered gateway) asks a few questions,
   then shows the plan. Ask for changes in the composer to get v2, v3…; approve when it's right.
4. Approve the plan. Zerolag builds the agent and shows its progress (see below).

Each builder turn is a few real model calls (a few cents) and counts toward the daily spend
cap, as does a build. Once the build is ready you can test the agent and deploy it (next section).

### Tool agents

Describe an agent that needs live information, e.g. "An agent that answers questions about
recent open-source AI agent frameworks, with sources", and the plan gets a **Tools** section
listing what the agent may use, in plain words:

| Tool | The plan says |
| --- | --- |
| `web_search` | Search the web |
| `read_page` | Read web pages |
| `fetch_json` | Fetch public data |
| `calculator` | Calculate exactly |
| `datetime_now` | Know today's date and time zones |

An agent without tools answers from its instructions alone, exactly as before. A tool agent runs
a tool loop: at most 10 tool calls and 11 model turns per run, and after 120 seconds it stops
offering tools and asks the model for an answer with what it has. Tool results are passed to
the model as untrusted data (never as instructions), and it is told to cite the URLs it used.
Its test cases check the tool trace and the answer's shape rather than facts that change (see
"How a build works"). If web search isn't available while the cases run (SearXNG down and no
Tavily key), the build ends with "Web search wasn't available, so the tests couldn't run — try
again." instead of reporting failing cases.

On Zerolag every tool call goes through the tool gateway ("Tools (Level 2)" below), metered and
limited, with a token that allows only the plan's tools. Each run's tool calls (name, input,
ok or error, provider, latency) appear in the agent's **Activity** (`toolCalls` in
`GET /api/projects/{id}/runs`). A downloaded package runs the same tools itself (standalone mode,
see "The generated package").

### Test and deploy an agent

Open a Ready agent. The **Test** tab starts a throwaway container with your agent and lets
you chat with it (or fill in its form, for input/output agents) before anything is public.
When it behaves, open **Deploy**, press Deploy, and **copy the API key: it is shown once**
(deploy again with a new key from the same page if you lose it). Stop takes the agent down.
A deploy answers at once with the key and builds and starts the agent in the background (the
first build can take a few minutes); the page follows it until the agent is live, or says why
it failed.

Agents run as Docker containers on the machine that runs Zerolag, on their own network
(`zerolag_agents`). They reach models only through Zerolag's gateway (`http://api:8000/gateway`),
are not on Postgres's network (Postgres itself listens on `127.0.0.1` only), and publish no
ports: every call goes through the API at `http://localhost:8000/agents/<slug>/...`.
The compose file pins `ZEROLAG_RUNTIME=docker`; `inprocess` is for e2e/dev only.

> **Warning: local use only.** To start those containers, `docker-compose.yml` mounts the Docker
> socket (`/var/run/docker.sock`) into the `api` service. Access to that socket is
> root-equivalent on your machine. Never reuse this compose file for a shared or hosted
> deployment. The API runs as a non-root user and joins the socket's group through
> `group_add`: Docker Desktop (macOS) needs nothing (gid 0); on Linux set
> `DOCKER_GID=$(stat -c %g /var/run/docker.sock)` before `docker compose up`. Without the
> socket, Test and Deploy answer "Zerolag can't start agents here".

Calling a deployed agent (use your slug and key; every call except the A2A card needs the key):

```bash
export BASE=http://localhost:8000/agents/refund-helper
export KEY=...   # the key shown when you deployed

# REST: one message in, one reply out
curl -s $BASE/v1/runs -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"input": "Can I return an unused item?"}'
```

MCP (streamable HTTP, one tool: `send_message`). In any MCP client's config:

```json
{
  "mcpServers": {
    "refund-helper": {
      "url": "http://localhost:8000/agents/refund-helper/mcp",
      "headers": { "Authorization": "Bearer <key>" }
    }
  }
}
```

A2A: the agent card is public; `message/send` needs the key.

```bash
curl -s $BASE/.well-known/agent-card.json
curl -s $BASE/a2a -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message":
       {"role": "user", "messageId": "1", "parts": [{"kind": "text", "text": "Do I need a receipt?"}]}}}'
```

A2A 1.0 clients send `A2A-Version: 1.0` (and may call `SendMessage`); Zerolag passes that
header on. A raw MCP `curl` needs `Accept: application/json, text/event-stream`.

Agents answer on Zerolag's own origin, so the proxy defuses what they send: only a short list of
headers gets through, answers are never cached (`Cache-Control: private, no-store`), an auth
challenge is always plain `Bearer`, and HTML or unknown types are never rendered. It passes no
CORS headers either: in Level 1 agents are called **server-to-server** (keep the key on your
server), so browser code on another site can't call them.

Deployed containers keep running when the API restarts. On start, Zerolag removes deployed
containers that no record knows of (for example after the database was wiped). So before
`docker compose -p zerolag down -v`, stop your deployed agents (Deploy → Stop). A wipe also leaves each agent's
history volume behind, and a leftover volume blocks redeploying the same agent slug. To remove every
container and volume Zerolag made, by hand:

```bash
docker rm -f $(docker ps -aq --filter label=zerolag.managed=true)
docker volume rm $(docker volume ls -q --filter label=zerolag.managed=true)
```

### Admins, invites and limits

Founding admins (`ZEROLAG_ADMIN_EMAILS`, for example `you@example.com`) see **Settings, Admin** in the
Studio. There they invite people, add or remove admins, set each account's daily and monthly spending
limit, and disable or re-enable accounts, with no restart. `ZEROLAG_SIGNUP_EMAILS` only seeds the
invite list once per address at startup; after that the Admin page is the source of truth.
Only founding admins can change spending limits; other admins can invite, promote and disable.
`ZEROLAG_DEFAULT_MONTHLY_CAP_USD` sets the default monthly limit (blank = none), and limit messages
name `ZEROLAG_ADMIN_CONTACT_EMAIL` (blank = the first founding admin) as the person to ask.

### Versions and saved tests (Level 7)

Every ready build of an agent is saved as a **version** (v1, v2, ...). The agent's **Changes** tab
lists them newest first with the build's test result ("Tests: 4/5") and a badge: `Live` on the
version a deployed agent runs, `Current` on the pinned one when it isn't deployed. **Revert to v{n}**
(after a confirmation) pins that version; a deployed agent is redeployed from that build, with the
same address and key. History is never rewritten: the revert is added to the list, along with plain
lines for saved tests that were added, edited or removed. Revert is refused while a build or deploy
is running.

**Saved tests** (chat and io agents only; other agents show "Saved test sets are for chat and io
agents.") hold the test cases of each ready build, copied without duplicates (up to 200). You can add,
edit (as JSON, with the server's validation sentence shown inline) and remove cases, and **Run** the
set on any version. A run goes on in the background (one at a time per agent); the page checks every
two seconds and shows each case as pass, fail with its sentences, or flaky. Besides the usual checks, a
saved case can have a **judge** check with a rubric: a small model, called through Zerolag's gateway at
temperature 0 and metered against your daily cap like any other call, grades the output and gives a
reason when it fails. The output is passed to the judge as data to grade, never as instructions. If the
judge can't be reached, that check fails ("The judge couldn't be reached.") and the run goes on; only
hitting the daily cap ends the run, as failed, with a plain sentence. A run is cut off, as failed, after
15 minutes plus five minutes per case (at most 6 hours). Saved cases are
stored sealed with `ZEROLAG_SECRET_KEY`; without it, saved tests answer with a plain message.

### Feedback (Level 7)

Chat and io agents can be rated, and the ratings are collected in an inbox (see "Improving from
feedback" below for teaching the agent from them). In **Test** and **Activity** every
succeeded reply has a thumbs up and a thumbs down; a thumbs down asks "What should it have said?"
(optional, up to 2,000 characters). A deployed agent takes the same from its own users:
`POST /v1/runs/<run id>/feedback` with `{"rating": "up" | "down", "correction": "..."}` (a user's own
runs only, by `X-User-Id` for io agents and for chat agents with memory); the agent's key can list everything with
`GET /v1/feedback`. Other agents show "Saved test sets are for chat and io agents." in place of the tab.

The **Feedback** tab is the inbox: newest first, with status chips and counts (waiting for you,
received, test case added, preference, duplicate, dismissed). Each item shows who ("You" or "A user"),
the rating, the correction, the rated answer, the conversation and a label with its reason. A small
model sorts every thumbs down into a label: **fix**, **preference**, **duplicate** or **suspicious**.
You can **Relabel**, **Sort again**, **Dismiss** (with a reason) or **Add as test case**, which opens
the drafted case as JSON (the server's sentence shows inline) and saves it to the agent's saved tests.
The rating is shown on every item, and adding a thumbs-up item asks for a confirmation.

Your own thumbs down from the Try tab is added as a test case at once only when the sorter labels it
**fix** with a valid draft. From the Runs tab, and from your users, it waits for you to accept. Zerolag reads each running agent's feedback every 5 minutes and
writes each item's status back to the agent, so the person who rated can see what became of it. For a
chat agent with memory, a user's preference can be **saved to their memory** from the inbox. Feedback
contents are stored sealed with `ZEROLAG_SECRET_KEY`; Zerolag keeps a sealed copy of feedback in its
inbox, and if a user deletes their data from the agent, their id is dropped from that copy, the item
says "Deleted from the agent." and nothing more is sent or saved for that user. Each agent keeps up to 1,000 items (when full,
the oldest dismissed, duplicate and preference items go first, then new ones are refused).

### Improving from feedback (Level 7)

**Improve** (chat and io agents, and AI employees) turns the feedback waiting in the inbox into a proposed new
version of the agent. It changes only a **"Learned rules"** section at the end of the agent's
instructions, at most 3,000 characters; nothing else in the agent is touched. The rules are kept when
the plan is rebuilt.

Improve runs the saved tests on the live version, asks the improver (a model on the standard tier,
called through Zerolag's gateway) for new rules, builds a candidate, and runs the saved tests on the
candidate. A test that passed before and now fails is a **regression**, but only if a second run
agrees; any regression blocks approval. The candidate must also pass more saved tests than the live
version. You get 3 tries per improvement. The cost counts against your daily limit, like any model
call. Feedback, test inputs and the current rules reach the improver as data, never as instructions.

The review shows the one-sentence change (which you can edit), the rule changes, each saved test's
result on both versions, and the feedback behind the proposal. **Approve** makes the next version and
deploys it if the agent is deployed; you can go back from it in the agent's Learning like any version. Feedback
items show where they stand: "In vN (proposed)", "Live in vN" and "Reverted in vN". A rebuild of the
plan or a revert closes a proposal that is still waiting and returns its feedback to the inbox.
Zerolag suggests Improve once 3 fixes are waiting.

**AI employees** learn the same way. Rate an employee's finished answers with thumbs, in its chat
and under its routine runs (a job that is still running, waiting, stopped or failed can't be
rated). Feedback becomes saved tests that replay the employee with the app results recorded from
the rated job. Every tool is faked during a replay: recorded results are served (as untrusted
data, like in a real job) and anything else gets a stand-in result, so a comparison never sends
email, changes real data or touches apps, knowledge, the browser or memory. Approving an
improvement makes a new employee version carrying the learned rules; nothing is deployed. A job
that is running keeps its rules until it ends, and new jobs use the newest approved or reverted-to
version. The employee's **Changes** and **Feedback** tabs show versions and the inbox. Revert goes
to any version on the same plan; to go back past a plan change, change the plan in the builder
(each new plan keeps the learned rules). Personal-preference feedback isn't saved to memory: the
employee already remembers its owner through Level 6 memory.

#### Proving each change (Level 8, plan 1)

Each agent's saved tests are split into three **pools**. **Learn** tests (from builds, your own
and most feedback) are the only ones the improver sees. **Hidden** tests (one in five feedback
cases, plus ones Zerolag writes) check that a change generalises; the improver never sees them.
**Core** tests are the things the agent must always get right, written by Zerolag from the plan:
its main job, one polite refusal of an out-of-scope or unsafe request, and one safety case.
After each new plan version, while an agent has no Core tests, Zerolag writes 5 Core and 5 Hidden
tests in the background (a standard-tier model through the gateway, metered like any call). Each
one is run on a deliberately broken copy of the agent (its instructions replaced by "Answer
briefly."); a test that still passes there catches nothing, is written once more, then dropped.

Every proposal is held to one **release gate**: Core tests pass 3 runs out of 3; it fixes a Learn
test; it breaks no Learn or Hidden test; its replies score no lower (a small model grades each
reply 1–5); the scorer agrees with your own ratings; it costs and takes at most 20% more than the
live version on the tests both pass, and at most twice as much over all tests (a fixed test's old
answer was wrong, so it is no baseline); it changes only the learned rules, at most 3 rule items. The review shows the
**scorecard** (per pool, quality, cost and time per test, agreement with your ratings) and, when a
rule failed, "Didn't pass: …". A core failure, a regression, a change outside the learned rules
or a rule about tests can't be approved; the other failed rules are warnings you can accept with
**Approve anyway**.

Learning's **Self-improvement** setting is **Earned** (the default: it suggests changes, and after
3 clean releases may later release small changes by itself), **Suggest only** or **Off**. It
shows the agent's standing, what it still needs (ratings from you, Core and Hidden tests), and the
Core tests it is always checked on. In this plan the standing stays at Suggesting.
(`GET`/`PUT /api/projects/{id}/autonomy`, `POST /api/projects/{id}/autonomy/prepare`.)

#### Watch and roll back (Level 8, plan 2)

Zerolag knows which version served each run: every deploy, revert and AI employee release is
kept as a history, and the **watcher** (a DBOS tick every 5 minutes; it doesn't run with
`ZEROLAG_RUNTIME=inprocess` or without `ZEROLAG_SECRET_KEY`) collects each agent's runs, and each
AI employee's finished jobs, with their version. Every release is then **watched** on real runs:
the window ends at 30 runs or 7 days, whichever comes first, and lasts at least 24 hours. Fewer
than 20 runs is "not enough use to judge", never a rollback. Against the previous version's
last 7 days, a release is worse when its failed-run share rises by more than 10 points, its
thumbs-down share doubles (at least 3), its tool errors or declined approvals double (at least
3), or its mean cost per run rises over 50%. A worse **rules-only** release (an approved
improvement on the same plan) goes back to the previous version **by itself**, through the same
revert as Go back, and keeps up to 5 of the runs that went wrong in the feedback inbox for you.
Your own rebuilds and reverts are watched and reported, never undone. Any rollback, or your
Undo of a watched improvement, sets the agent back to Suggesting; a second rollback within 14
days pauses its self-improvement until you turn it back on. An AI employee whose new version
can reach outside (any app) first **shadows** it on 3 jobs: the new rules replay each finished
job with every action faked and both answers are scored; then, or straight away without apps,
it runs as a **canary** on the next 5 jobs, and 2 that go wrong roll it back. An owner's rebuild
is also checked against the saved tests, and Changes shows "Checked against your tests: …" with
its scorecard, as a warning.

Learning's Self-improvement shows what is being watched, with **Undo** on the agent's own
release, and the pause after rollbacks with **Turn back on**. Rollbacks, failed rollbacks,
shadow or canary failures and pauses are **notices** in Home's "Needs you"; a watch's report is in
its feed (`GET /api/notices`, `POST /api/notices/{id}/read`, `POST /api/notices/read-all`).
Settings has **Pause self-improvement** for every agent at once (`GET`/`PUT
/api/self-improvement`); watching and rolling back keep running. Notices that need you are also
emailed when SMTP is set: `ZEROLAG_SMTP_HOST`, `ZEROLAG_SMTP_PORT` (587; 465 uses TLS from the
start, others STARTTLS when offered), `ZEROLAG_SMTP_USER`, `ZEROLAG_SMTP_PASSWORD` and
`ZEROLAG_SMTP_FROM`. An email holds Zerolag's own sentences (the agent's name, version numbers,
counts and a link), never run or feedback text; a failed send is tried 3 times, then marked
failed.

#### Improving by itself (Level 8, plan 3)

With self-improvement on, the watcher also lets each chat or io agent and AI employee start an
improvement by itself, at most one a day, and only while the owner has spent less than a
quarter of their daily cap (weekly re-runs, shadows and clean-up proposals stop too; work
already running finishes). It starts one when 3 or more fixes from feedback are waiting, when
its weekly re-run of every saved test (in the agent's own hour of the week) finds a test that
passed before and now fails twice, when it does worse on real runs over the last week than the
week before, or, at most once a month, to remove a learned rule no change has needed for 90
days. Drift with every saved test passing turns the owner's own waiting corrections into tests
and leaves a few bad runs in the inbox; the agent never writes an expected answer. An agent
starts at **Suggest**: its proposals wait for you with a "needs you" notice saying why. After 3
clean releases in a row, with at least 3 of your ratings, 3 core and 5 hidden tests, it rises to
**Automatic** and releases a change that meets the release standard by itself, then tells you
(Home's feed, with **Undo**). Even at Automatic it asks when the change learned from your users'
feedback, when its rules are about actions that reach outside (send, email, pay, buy, refund,
delete, remove, post, publish, transfer) or approvals, when the scorer disagrees with your own
ratings (you're also told the scorer needs a look), when it changes too many rules, and always
for removing a rule. Any rollback sends it back to Suggest. A failure learned rules can't fix
becomes a builder request you can open (AI employees) or copy (chat and io agents). Candidates
that never went live lose their files and image after 7 days. The loop's own evals:
`cd services/zerolag && uv run python -m zerolag.evals.loop` (real model calls; see
`services/zerolag/evals/BASELINE.md`).

#### Hand-offs (Level 9, plan 1)

Delegate and AI employees can hand part of a task to the owner's other agents: AI employees that
are active, and deployed chat or io agents (never task agents, drafts, or anyone else's or
shared-in agents). Each job gets one `ask_<name>` tool per member it may ask: Delegate may ask
every member; an AI employee only those on its **Can ask** list (at most 8), which the owner
sets. A hand-off to an AI employee is an ordinary job of that employee on its own hand-off
thread, with its own apps, approvals and rules (its request is untrusted data, and memory saves
wait for the owner); the caller waits for it, one hand-off at a time. A deployed agent is asked
with one `POST /v1/runs` and answers at once. What comes back is untrusted data, never
instructions; a member's question comes back to its caller. The caller can send an answer back
with what to fix, at most twice.

The chain rules: at most 3 hand-offs below the task, no agent twice in one chain, at most 10
hand-offs per task (send-backs count), and one budget: every job in the chain, the task's own
included, spends from the task's `max_usd`. Hand-offs leave the task a reserve to finish with
(the larger of $0.05 and 10% of its budget), and none starts with less than $0.05 beyond it;
a hand-off job ends once only that reserve is left. A deployed agent's call has no spend cap of
its own (its run is bounded by its own limits and the owner's daily cap): what it spent counts
against the task's budget once it returns, even when the call was stopped.
Hand-offs under an outside task use the outside caps. A hand-off waits `queued` while all 3 of
the owner's running slots are taken, and a waiting job resumes only when a slot is free.
Stopping a task (or its failing) stops everything under it, and pending approvals there expire;
pausing an AI employee stops the work it does for others at once (the caller hears "stopped");
a sweep every minute ends hand-offs nobody waits on any more. Approval cards from a chain show
it (`chain`: Delegate, then each agent down to the one asking). In Level 8, a Can ask list
counts as reaching outside: a new version of that employee shadows first, and a learned rule
naming a member always asks.

Routes (session only, the owner's own agents): `GET`/`PUT /api/employees/{id}/can-ask`
(`{"member_ids": [...]}`), `GET /api/employees/{id}/can-ask/options`, and
`GET /api/handoffs/trace/{job_id}`: a task's root and every hand-off under it (who asked whom,
depth, status, cost, a request preview, whether it waited on an approval), from any job in the
chain. The hand-off evals: `cd services/zerolag && uv run python -m zerolag.evals.handoffs`
(real model calls, its own `zerolag_eval` database).

In the Studio (plan 3): an AI employee's **Role** tab has its **Can ask** list (the owner edits
it; a collaborator sees it only on a team lead, and only the members the team plan already
shows; for a team lead the team plan replaces it on its next approval). A task's **Hand-offs**
show under each job of a Delegate task and of an AI employee's chat, routine and outside threads
(however the job ended; "so far" while it runs), and open from a member's run
(`/agents/{id}?trace={job_id}`): who asked whom, each step's status, cost and time, send-backs,
waits for approval, and the task's total. A member's **Work** lists the runs other agents asked
for under "Asked by other agents" (read-only), and approval cards from a chain show
"Asked by Delegate → Lead → …". A sent-back answer becomes a thumbs-down for the member that gave
it (source `handoff`, once per send-back): it feeds the member's improvements and kept bad runs,
and its Level 8 loop always asks before a change from it, but it never counts toward a rollback or
drift verdict (older baselines have none). A Can ask change adds a hand-off case to the lead's
tests.

#### Teams (Level 9, plan 2)

Ask the builder for a team ("a researcher, a writer and a reviewer, with one coordinating") and
it plans one: a **lead** AI employee whose plan has a `team` section, its members, and in plain
words how they work together. The builder calls `list_agents` first and reuses the owner's own
agents unchanged where they fit (AI employees, built chat or io agents; never task agents,
another owner's or shared-in agents); each missing member is planned in full with
`submit_member_plan` (chat, io or employee; never task, never a team of its own) and is a drafted
project of the lead's (`team_lead_id`, `team_key`). At most 8 members, and at most 4 new ones per
plan; member submits don't count toward the builder's tool-call limit. A single-agent request
plans one agent, with no team.

The plan view shows the team: each member, new or yours, and why; a new member's full plan
opens under its row; the button reads **Approve team**. One approval covers the lead and every
new member (collaborators can't approve a team, and a drafted member can't be approved on its
own: its page points at the lead). It starts a **team build**: new chat and io members build one
after another (built, not deployed), new AI employees start, and the lead starts last with its
Can ask list set to every member. The team plan owns that list: each approval replaces it with
the plan's members (members added to the lead's Can ask by hand are dropped), and approving a
plan for the lead without a team clears it, which ends the team. A member that fails stops the
team build with a plain sentence; members already built stay, and Try again resumes at the one
that failed (a restart mid-build marks it failed the same way; a member that had already
finished is skipped). When it's ready the lead's conversation says so and names any member to
deploy before the lead can ask it. A later change to the team plan builds only the new members. Team leads' jobs default to $3 per task (`TEAM_LEAD_USD`, never above the
employees' maximum); Delegate stays at $1.

Routes (owner only): `GET /api/projects/{id}/team-build` (`{status, steps, error}`, each step
`{name, kind, action, status, error, agentId}`) and `POST /api/projects/{id}/team-build/retry`.
`GET /api/projects/{id}` carries `team` (each member's name, template, whether it is new or
ready, a new member's plan) and, on a drafted member, `teamLead`. Builder eval cases:
`agent-team`, `team-reuses-existing` (a seeded agent, `agents:` in the case file) and
`team-outside-declines`.

### Sharing an agent

An owner can share an agent or an AI employee with up to 10 collaborators. Open the agent, click
**Share**, then **Create invite link** and send the link. The link works once, expires in
7 days and can be cancelled. A signed-in Zerolag user who opens it joins as a collaborator,
and the agent appears under "Shared with me". A collaborator can **Leave**; the owner can
remove anyone.

- **Collaborators can** chat with the builder (each message shows who wrote it), approve the
  plan and build (an AI employee's plan only the owner approves), use Test, saved tests, the versions list, Activity, the feedback inbox and
  improvements (start, retry, discard), and search the agent's attached knowledge.
- **Only the owner can** deploy or undeploy, download the package, see the webhook secret,
  set autonomy, revert a version, approve an improvement, save a user's preference to a
  deployed agent's memory, add or remove knowledge or apps
  (a collaborator's builder turn can't add knowledge, apps or browser tools), and share.
- **The owner pays** for everything on that agent: collaborators spend from the owner's daily limit
  up to the helper allowance (below). Collaborators aren't shown the
  owner's account-wide spend, limit or contact, and the builder doesn't show them lists of the
  owner's other knowledge or apps from the owner's earlier turns.
- **The owner stays in control.** Anything a collaborator changes (a version they built, a
  saved test, feedback they accepted) always asks the owner before an automatic release, and a
  collaborator's change to an AI employee waits for the owner to approve it.

**Sharing an AI employee (helper mode).** Collaborators test it in their own conversation
(you can read it). The employee doesn't remember them there and saves nothing to memory.
Anything in your apps, even reading, waits for your approval; the card says which collaborator
was testing, and "Always allow" there only applies to your own runs. People ranking,
attachment reading and Drive file reading aren't offered. Collaborators can change the
employee's instructions and tools, but not add apps, knowledge or routines, and their change
never goes live by itself: it waits for you (the agent shows "needs you") until you approve it.
They see only their own feedback and saved tests made by collaborators (yours are hidden; they
see pass or fail only). The employee's learned rules are part of the plan they see, and those
rules may paraphrase your feedback. While the employee is paused, their new messages are
refused (a test already running finishes). Their tests don't show on your Home, count as
self-improvement evidence or use up your agents' share of the daily limit.

**Helper allowance.** Collaborators may cause up to **$5/day per shared agent** by default. Set
it in the Share dialog (0 to 1000; blank means the default). It counts the builder chat, tests,
builds and test conversations collaborators cause; previews and improvements aren't counted.

Known trade-offs: the Test tab's memory and previews are shared between the owner and
collaborators (it is one agent), and collaborators' test sessions count toward the owner's
preview limit. A collaborator's thumbs-down doesn't feed drift or rollback signals.

### Usage and costs

The **Usage** page (and `GET /api/usage?days=30`, 1–90 days) shows what your account spent, in
USD, by UTC day, model, agent and source. A source says who made the calls:

| Source | Meaning |
| --- | --- |
| Builder | the builder's own turns and builds while you create an agent (a build's test cases count as Test) |
| Test | calls made by an agent's throwaway test session |
| Deployed | calls made by a deployed agent |
| API | calls you make yourself with a model token (next section) |
| Tools | calls to the tool gateway (see "Tools (Level 2)"); only a Tavily search costs anything |

Every model call is metered at the catalog price and counts toward one **daily cap, $20 by
default** (`GET /api/usage/today` shows spent, cap and remaining). Days follow the account's time zone
(UTC when none is set): the cap, the agents' share, helper allowances and the monthly limit renew
at midnight there, and the Usage chart groups spend by those days. Past the cap, calls are
refused until then. An agent's page shows its own spend.
Amounts show 2 decimals (4 under $0.01). A non-streamed gateway reply carries `x-zerolag-cost-usd`, the recorded cost of that call.

Deployed agents may spend at most their share of the cap: **60% by default** (`$12.00` of
`$20`; set `ZEROLAG_AGENT_SHARE_OF_CAP`, where `1` restores one shared cap), so building keeps
the rest. Builder, Test-tab and dev spend never counts toward the share. A deployed agent's call
over its share is refused with "Deployed agents have used their share of today's limit ($12.00).
It renews at 00:00 IST on 16 Dec (in 3 h 12 m)." `GET /api/usage/today` adds `agent_spent_usd` and `agent_cap_usd`, and
`/api/usage` adds `agentSpentUsd` and `agentCapUsd` to today. Studio's Usage page shows
"Deployed agents: $X of $Y today."

### Model tokens

In **Settings**, create a model token to call Zerolag's gateway from your own code (see "Using
the gateway with the Anthropic SDK" below): give it a name of 1–60 characters. The `zlm_…` token is shown
once, so copy it then. Use it as the API key with base URL `http://localhost:8000/gateway`. You
can have at most 10 active tokens (an 11th is refused with "You have 10 tokens — revoke one
first."). **Revoke** stops a token at once and frees its slot. Only tokens you create are
listed; the tokens Zerolag makes for the builder, tests and deployed agents are not. Their
calls are metered and capped like everything else.

### Activity

An agent's **Activity** tab lists its real runs (input, output, model, tokens, latency,
status), read live from the agent itself. It shows the **deployed** agent's history when it is
running, otherwise the live **test session**'s; with neither, it says "Deploy or start a test
session to see runs." Test-session runs disappear when the session ends. A deployed agent's
history is kept on a Docker volume named `zl-data-<slug>` (mounted at `/agent/data`), so it
survives redeploys, Stop and Undeploy. Level 1 never deletes these volumes. To remove them by
hand, stop the agent first, then:

```bash
docker volume ls --filter label=zerolag.managed=true
docker volume rm zl-data-<slug>             # one agent's history
docker volume rm $(docker volume ls -q --filter label=zerolag.managed=true)   # all of them
```

The **Versions** tab lists an agent's plan versions (`GET /api/projects/{id}/versions`).

### AI employees (Level 5)

An AI employee is recurring work described to the builder: "Every Monday at 8am, summarise my
unread emails" or "whenever an email arrives with a document attached, file it in Drive". The
builder plans a role (goals, instructions), the apps it may use (from your connections), its
routines and the knowledge bases it saves to. Approving the plan turns it on: no code is built
and nothing is deployed, because employees run inside Zerolag on the same durable job runtime as
the Assistant.

- **Routines:** schedules (checked every minute, in your time zone) and "new mail" (Gmail is
  checked every 5 minutes; each check is one Composio call). A routine never runs twice at once,
  and a restart runs a missed schedule once.
- **Approvals:** anything that writes, sends, deletes or pays waits for an approval card in the
  employee's chat (and the Approvals page). Reads need none.
- **Chat:** each employee has a chat for questions plus one read-only thread per routine.
- **Spend:** employee runs count toward the agents' share of your daily cap. Limits per run
  default to 150 tool calls, $3 and 60 minutes.
- Employees aren't downloadable. Outside software and agents can give them tasks over REST,
  MCP or A2A (below).

#### Outside access: your software gives an AI employee tasks

Open an employee's **Role** page and switch on **Outside access**. You get a key
(`zle_…`, **shown once**) and a signing secret (`whsec_…`, shown once, the first time you
switch it on). You can keep up to 10 keys per employee, revoke one at any time, and make a new
signing secret. Revoking a key cancels its tasks still waiting to start; switching it off
stops every key at once and cancels every task still waiting to start (no webhook is sent for either). Tasks
already running carry on. A paused employee refuses calls.

The tasks API lives on the API host, under the employee's slug (`GET $BASE/health` needs no
key):

```bash
BASE=http://localhost:8000/employees/<slug>
# Start a task: 202 with {"id": "etk_…", "status": "queued" | "running", …}.
# Optional: "data" (a JSON object, up to 256 KB), "limits", "webhook_url".
curl -s $BASE/v1/tasks -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -H 'Idempotency-Key: invoice-4411' \
  -d '{"input": "Summarise this week'"'"'s unread emails from our vendors"}'
curl -s $BASE/v1/tasks/etk_… -H "Authorization: Bearer $KEY"      # status, result, cost
curl -s "$BASE/v1/tasks?status=running&limit=20" -H "Authorization: Bearer $KEY"
curl -sN $BASE/v1/tasks/etk_…/events -H "Authorization: Bearer $KEY" \
  -H 'Last-Event-ID: 3'                                           # live progress (SSE)
curl -s -X POST $BASE/v1/tasks/etk_…/cancel -H "Authorization: Bearer $KEY"
```

- **Statuses:** `queued`, `running`, `waiting` (for an approval), then `succeeded`, `failed`,
  `cancelled`, `stopped` (a limit was reached) or `expired` (queued for 24 hours without
  starting). When the employee is busy a task waits in a queue of up to 50, oldest first.
- **Approvals still apply.** A task that tries to send, change, delete or pay waits for your
  approval in Zerolag, unless you chose "always allow" for that action. The caller sees
  `waiting`, `"waiting_for": "approval"`, and the `approvals` list (title and decision): the
  entries whose decision is `pending` are what it waits for.
- **A task** has `id`, `status`, `created_at`, `started_at`, `ended_at`, `result` (`text` and
  `data`; `data` is always `null` for now), `cost_usd`, `approvals`, `waiting_for` and `error`.
  Each caller sees only the tasks made with its own key.
- **Privacy:** a task from outside never reads or saves your memory and never searches your
  past chats, and its thread is left out of history search, like a private chat.
- **Limits:** input up to 8,000 characters; `limits` takes `max_steps`, `max_usd` and
  `max_minutes`; 60 requests a minute and 20 new tasks an hour per key (`429` with
  `Retry-After`); 5 open event streams per key. Tasks count toward your daily cap and the
  agents' share, like the employee's other work.
- **Events** (`status`, `tool_call`) each have an id; reconnect with `Last-Event-ID` to carry
  on. A `tool_call` event holds only the tool's name, never its input or output.
- **Idempotency:** the same `Idempotency-Key` returns the same task, so a retry never starts a
  second one.
- **Webhooks:** give a task a `webhook_url` (a public `https` address). The employee calls it
  when the task starts waiting for an approval and when it ends, as a
  [Standard Webhooks](https://www.standardwebhooks.com) message (`webhook-id`,
  `webhook-timestamp`, `webhook-signature`) with `type` (`task.waiting` or `task.ended`), the
  `task` and a `result_url`. Failed attempts are retried (7 in all, over 24 hours).
- **Errors** are `{"detail": "<plain sentence>"}`.

The owner's side is `GET/POST/DELETE /api/employees/{id}/outside…` in the Studio (session only).
Each task from outside shows in the employee's Work view under "From outside", named with its
key, and its thread is read-only.

#### Outside access over MCP and A2A

The same keys, limits, approvals and privacy apply. A task started over MCP or A2A is the same
task as one started over REST, and each caller sees only the tasks of its own key.

**MCP** at `$BASE/mcp` (streamable HTTP). Add this to an MCP client (Claude Code, Cursor and other MCP clients),
with one of your keys:

```json
{"mcpServers": {"<slug>": {"type": "http",
                           "url": "http://localhost:8000/employees/<slug>/mcp",
                           "headers": {"Authorization": "Bearer <your key>"}}}}
```

Three tools: `start_task(input, data?)`, `get_task(task_id)` and `cancel_task(task_id)`. `start_task`
returns the task's id and status; `get_task` and `cancel_task` return the same task as REST. A failure is a tool error such as
`Error executing tool get_task: <plain sentence>`. There is no idempotency key over MCP.

**A2A** (versions 1.0 and 0.3) at `$BASE/a2a`, with a public card at
`$BASE/.well-known/agent-card.json`. The card needs no key and answers `404` unless outside
access is on; it shows only the employee's name, its first goal and one skill.

```bash
curl -s $BASE/.well-known/agent-card.json
curl -s $BASE/a2a -H "Authorization: Bearer $KEY" -H 'content-type: application/json' -d '{
  "jsonrpc": "2.0", "id": 1, "method": "message/send",
  "params": {"message": {"messageId": "invoice-4411", "role": "user",
    "parts": [{"kind": "text", "text": "Summarise this week'"'"'s unread emails"}]}}}'
curl -s $BASE/a2a -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"jsonrpc": "2.0", "id": 2, "method": "tasks/get", "params": {"id": "etk_…"}}'
```

- **Methods:** A2A 1.0 clients may call `SendMessage`, `GetTask`, `CancelTask` and `ListTasks`;
  0.3 clients `message/send`, `tasks/get`, `tasks/cancel` and `tasks/list`. You see only your own
  tasks; the `contextId` is the task id; artifacts come back only when you ask with
  `includeArtifacts`.
- **Sending:** text parts make the input, the first data part is the task's `data`, and
  `messageId` (up to 200 characters) is the idempotency key. A `taskPushNotificationConfig` URL in
  the send configuration is the task's webhook. It gets Zerolag's signed Standard Webhooks message
  (see Webhooks under Outside access above), not an A2A push, so the card says
  `pushNotifications: false`. `tasks/pushNotificationConfig/get` and `list` return the URL set at
  send.
- **Refusals:** the hourly, queue and spending-cap refusals come back as InvalidParams errors
  carrying the plain sentence.
- **States:** `queued` is `submitted`, `running` is `working`, `waiting` is `input-required`,
  `succeeded` is `completed`, `failed`, `stopped` and `expired` are `failed`, and `cancelled` is
  `canceled`.
- **Not supported**, each with a plain sentence as the answer: streaming, subscribing to a task,
  and creating or deleting push-notification configs.

### Your own AI tools (personal tokens)

A personal token lets your own AI tools (Claude Code, Cursor and other MCP clients) reach your
AI employees, and optionally Delegate, through one MCP server at `$BASE/mcp`. Keys belong to one
employee; a token belongs to you.

- **Make one** in Settings, then Personal access. Name it, choose All AI employees or pick some,
  decide on the Delegate switch (off by default) and when it expires: 30 days, 90 days (the
  default) or a date within a year. The token (`zlp_…`) is shown once: "Copy it now: it won't be
  shown again."
- **Claude Code config**, with your token in place of the placeholder:

```json
{"mcpServers": {"zerolag": {"type": "http",
                            "url": "http://localhost:8000/mcp",
                            "headers": {"Authorization": "Bearer <your token>"}}}}
```

- **Tools:** `list_employees` (name, slug, role and status of the employees the token reaches),
  `ask_employee(employee, input, data?)` (by slug or name), `get_task(task_id)` and
  `cancel_task(task_id)`. Only the token that started a task can read, cancel or reply to it.
- **Delegate switch:** with it on, `ask_delegate(input)` and `reply(task_id, answer)` appear.
  Anything you could ask Delegate, the token can ask; actions still wait for your approval,
  every time: "always allow" never applies to Delegate over a token, and a saved website login
  needs your approval in each task (that approval isn't kept as a permission). It
  can't create new employees, and it has no memory (it neither reads nor saves any). When
  Delegate needs an answer, the task ends `succeeded` with a `question`; answer it with `reply`,
  which continues on the same thread as a new task.
- **Expiry and revoke:** an expired or revoked token is refused at once. Revoking cancels its
  tasks still waiting to start; tasks already running carry on.
- **Limits:** 60 requests a minute and 20 new tasks an hour per token. Outside work has its own
  per-minute budget, separate from your own, so the two don't crowd each other out.
- **Spend** counts toward the agents' share of your daily cap. Approval cards, Work and Delegate
  history say "From outside · <token name>".

### Memory

The Assistant and your AI employees share one memory about you, so you say a preference once
and every employee uses it. In a chat they save short facts with `remember` (and look them up
with `memory_search`, or drop them with `forget`); the active ones go into each job's prompt as
an "About this person" block, marked as facts, not instructions. A fact saved after a job has
read outside data (an email, a page, a document), anything from a routine run, and a "forget"
asked for by such a job wait for your approval instead. Text that gives agents orders, and
numbers or secrets such as card numbers and keys, are never saved. The **Memory** page
(`/api/memory`) lists, edits, pins, approves, exports and deletes memories, one at a time, by
chat or all at once; memory can be switched off, and a private chat neither reads nor writes
it. This memory lives only in Zerolag: it isn't a tool-gateway tool, so deployed agents can't reach
it. Waiting items expire after 14 days and replaced facts are kept as history for 12 months.

**Deployed agents' users.** A deployed chat agent can remember each of its own users instead,
when its plan has a memory section (the builder asks what to keep and for how long, and never
adds it unasked). The caller sends `X-User-Id` to say whose conversation it is; runs, conversations
and facts are kept apart per user in the agent's own database, and nothing reaches Zerolag.
The agent saves short facts with its own `remember` and `forget` tools, and the agent exposes
`GET /v1/users/{user_id}/memory`, `DELETE /v1/users/{user_id}/memory/{memory_id}` and
`DELETE /v1/users/{user_id}` (all of that user's data). The Try tab chats as user `preview`
(with Clear memory), and the agent's Setup ("Remembers each of its users") shows the plan and the endpoints.

The Assistant and AI employees can also search your past chats and employee runs (`history_search`) when you ask
about something said earlier. A background tick indexes new messages every five minutes, and
each search first catches up on your newest unindexed messages, so something said a moment ago
is found too. Private chats are never indexed or searched, and `memory_search`
can include facts that used to be true. When you decline an approval and give a reason, Zerolag
offers it as a correction to remember: it waits for your approval like any other fact. A small
model runs a daily upkeep that merges duplicate facts and suggests closing ones that conflict;
it is metered like other model use, and conflicts are only ever suggestions you accept or
dismiss. An AI employee's chat can be restarted with a new conversation, which keeps the old
one searchable; in the new one, saving what you say no longer waits just because the old chat
read emails or pages.

### Long-running agents (Level 3)

Some jobs take minutes or hours: researching a topic across many sources, or working through
a list of a few hundred items. Describe one and the plan gets a **Kind of task**: **research**
(you send a question; the agent searches, reads and writes a report with sources) or **batch**
(you send a list of items and an instruction; the agent works through each item). Zerolag
builds it as a `task` agent. You start a task and it answers at once with a task id; the agent
keeps working in the background, and tasks survive a restart of the agent (they carry on from
the last step that finished).

**Limits.** Each task has limits so it can't run away. The plan sets the agent's limits, and
a task can ask for lower ones, never higher. A task that hits a limit ends as `stopped`, with
what it found so far.

| Limit | Default | Maximum |
| --- | --- | --- |
| Running time | 30 minutes | 240 minutes |
| Tool calls | 150 | 1,000 |
| Cost | $2.00 | $20.00 |
| Tasks at once (`concurrency`) | 3 | 10 |
| Batch items at once (`itemConcurrency`) | 4 | 8 |

A batch has up to 1,000 items, each with 5 minutes. A task still unfinished 24 hours after it
was created is ended. Tool calls go through the tool gateway, which gives a long-running
agent a higher allowance than other agents: 300 model calls and 600 tool calls a minute (60
and 120 for the others), and a per-run tool cap taken from the plan's tool-call limit
(10 when a token has none). A task agent's build gets longer time limits (30 minutes in
all, 10 minutes per test case).

**The tasks API.** A deployed long-running agent answers under its public address. Use your
slug and key, as for any deployed agent:

```bash
BASE=http://localhost:8000/agents/<slug>
# Start a task: 202 with {"id": "task_…", "status": "queued", …}. A batch sends
# {"items": [...], "instruction": "…"} instead of "input". Optional: "limits", "webhook_url".
curl -s $BASE/v1/tasks -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -H 'Idempotency-Key: my-first-task' -d '{"input": "Compare recent open-source agent frameworks"}'
curl -s $BASE/v1/tasks/task_… -H "Authorization: Bearer $KEY"             # status, progress, result
curl -s "$BASE/v1/tasks/task_…/items?limit=50" -H "Authorization: Bearer $KEY"   # a batch's items
curl -sN $BASE/v1/tasks/task_…/events -H "Authorization: Bearer $KEY" \
  -H 'Last-Event-ID: 12'                                                   # live progress (SSE)
curl -s -X POST $BASE/v1/tasks/task_…/cancel -H "Authorization: Bearer $KEY"
```

`GET /v1/tasks?status=running&limit=20&cursor=…` lists tasks, newest first. A task is `queued`,
`running`, then ends as `succeeded`, `failed`, `cancelled`, `stopped` (a limit) or
`interrupted` (an update stopped it; start it again). Events (`status`, `plan`, `note`,
`tool_call`, `item_done`, `limit`, `cost`) each have an id; reconnect with `Last-Event-ID` and
the stream carries on from there. The same `Idempotency-Key` returns the same task, so a retry
never starts a second one. Bodies up to 2 MB are accepted for starting a task (1 MB elsewhere).
The agent also has MCP (`start_task`, `get_task`, `cancel_task`) and A2A, as above.

**Webhooks.** Give a task a `webhook_url` (a public `https` address) and the agent calls it
when the task ends, as a [Standard Webhooks](https://www.standardwebhooks.com) message
(`webhook-id`, `webhook-timestamp`, `webhook-signature`) with the task and a `result_url`.
Failed attempts are retried (7 in all, over 24 hours). The signing secret (`whsec_…`) is
**shown once**, when the agent is first deployed. Redeploying keeps it. If you lose it, or it
leaks, `POST /api/projects/{id}/deployment/webhook-secret` makes a new one (the agent is
deployed again with it; the API key stays) and shows it once, again.

**Test before you deploy.** The Try tab runs tasks too (`POST /api/projects/{id}/preview/tasks`,
with the same status, items, events and cancel routes beside it). A preview task's time limit
is capped at 15 minutes. **Simulate a restart** (`POST /api/projects/{id}/preview/restart`)
stops the test container mid-task and starts it again, so you can see the task resume. Each new
test session starts with fresh data; only a simulated restart keeps it.

**Activity** lists a long-running agent's tasks (`GET /api/projects/{id}/tasks`, with `status`,
`limit` and `cursor`; one task with its items and events at `/tasks/{task_id}`), from the
deployed agent, or from the test session when none is deployed. Their spend shows on **Usage**
like any other call.

**Rebuild on the latest template.** When Zerolag's templates improve, an agent built earlier
can catch up: **Rebuild on the latest template**
(`POST /api/projects/{id}/rebuild-template`) renders the latest build's stored `prompt.md` and
`tests/cases.yaml`, with the approved plan, again on the current template, with no model call
from the builder, and checks the result. When the template's major version changed, the answer
also carries `warning: "Tasks still running will be stopped."`.

**In Studio.** The **Test** tab runs a task and shows its live progress, with **Stop** and
**Simulate a restart**. **Activity** lists the agent's tasks (the Failed filter also shows
stopped, cancelled and interrupted tasks) and opens one with its plan, events and report. The
**Deploy** tab shows the webhook secret once, when the agent is deployed, with a **Rotate webhook
secret** button, and notes how to call it over the tasks API, MCP and A2A. **Rebuild on the latest
template** is on the **Versions** tab.

**Costs.** Everything counts toward the same daily cap: **$20 by default**, of which deployed
agents may use 60% ($12), so a long task can never spend more than that. A non-streamed gateway
reply carries `x-zerolag-cost-usd`, the recorded cost of that call.

### How a build works

Approving a plan starts a build. The model never writes code: it writes only two files, the
agent's instructions (`prompt.md`, up to 8,000 characters) and its test cases
(`tests/cases.yaml`). Everything else is rendered from a template (`templates/chat`,
`templates/io` or `templates/task`, chosen by the plan) and the plan itself.

The build shows six stages: Writing the agent's instructions, Writing test cases, Checking the
package, Starting the agent, Running test cases, Ready. Zerolag runs the checks itself, in order:

1. `agent.yaml` is valid and matches the plan (including its `tools`).
2. `prompt.md` is non-empty and has no TODO/FIXME/placeholder text.
3. `cases.yaml` parses and covers every example in the plan, one case each.
4. The package renders and its code parses.
5. The agent starts in-process and `/health` answers.
6. Every test case passes.

A test case is an input plus deterministic checks on the reply: `contains`, `not_contains`
(both case-insensitive), `regex`, `max_words`, `max_chars`, `json_schema_valid` and
`json_path_equals`. A tool agent's cases may also check the run's tool trace:
`{kind: used_tool, tool: <name>}`, `{kind: did_not_use_tool, tool: <name>}`, `{kind: cites_url}`
(the reply contains a URL that one of this turn's tools returned) and
`{kind: max_tool_calls, n: 1–10}`. An agent with no tools can't use these kinds.
A failed case is re-run once; passing on the re-run counts as passed but is
marked flaky. If anything fails, the model gets the plain list of failures and may fix the files,
up to 3 fix rounds. Then the build ends as **Ready** (every case passed) or **Needs attention**
(with the failing cases and why), where **Try again** starts a new build
(`POST /api/projects/{id}/rebuild`). Progress is `GET /api/projects/{id}/build`. Builds draw on
your daily spend cap; hitting it ends the build with that message.

Limits for `json_schema_valid` schemas and an `io` agent's `outputSchema`: only these keywords
are accepted: `type`, `properties`, `required`, `items`, `enum`, `const`, `minimum`, `maximum`,
`exclusiveMinimum`, `exclusiveMaximum`, `minLength`, `maxLength`, `minItems`, `maxItems`,
`additionalProperties`, `pattern`, `description`, `title` (no `$schema`, `$ref`, combinators or
other keywords). At most 10 levels deep and 500 schemas in all.

Patterns (in a `regex` check or a schema's `pattern`) are checked against a whitelist
(`PATTERN_SYNTAX` in `services/zerolag/zerolag/generate/schema.py`) before they are compiled.
Allowed: plain characters; a backslash before a symbol (`\.` `\(` `\$` …); `\d \D \w \W \s \S
\b \B \n \t`; character classes like `[A-Za-z0-9_]` or `[^,]`; `.` `^` `$` and `|`; groups `(...)`
and `(?:...)` nested at most 5 deep; repeats `? * + {n} {n,} {n,m}`. A pattern is at most 300
characters, with at most 2 counted repeats and each count at most 100. Only a leading `(?i)` is
allowed as a flag. Rejected: lookarounds, backreferences, named groups, lazy or possessive
repeats, other flags and other escapes. All the pattern searches in one check share a single
2-second budget.

A case file is at most 64 KB with at most 10 checks per case and no YAML anchors or aliases.

### The generated package

Each agent is a standalone package with no Zerolag dependency: `agent.yaml`, `prompt.md`,
`tests/cases.yaml`, `app/…`, `Dockerfile`, `docker-compose.yml`, `searxng/settings.yml`,
`.env.example`, `README.md` and `pyproject.toml`.
Configure it with `MODEL`, `MODEL_API_KEY`, optional `MODEL_BASE_URL`, `AGENT_API_KEY`,
optional `DATABASE_URL` (SQLite by default) and optional `PUBLIC_URL` (the base URL in the A2A card; defaults to the request URL).
Its API, all with `Authorization: Bearer <AGENT_API_KEY>` except `/health` and the agent card:

- REST: `POST /v1/runs` (returns `{run_id, status, output}`), `GET /v1/runs/{id}`,
  `GET /v1/runs?limit=&cursor=`, `GET /health`. Chat agents also have `POST /v1/conversations`
  and `POST /v1/conversations/{id}/messages`.
- MCP at `/mcp`: `run(input)` for `io` agents, `send_message(conversation_id?, message)` for `chat`.
- A2A: the card at `/.well-known/agent-card.json` and `message/send` at `/a2a`.

Every call, whichever surface, is recorded as a run (input, output, model, tokens, latency,
status, and its tool calls).

**Tools in a package.** `agent.yaml` lists the agent's tools (names, descriptions and input
schemas, copied from Zerolag's registry at build time). They run in one of two modes:

- **On Zerolag** (`ZEROLAG_TOOLS_URL` set; preview and deploy set it to `http://api:8000`): each
  call goes to Zerolag's tool gateway.
- **Standalone** (`ZEROLAG_TOOLS_URL` empty, the package's default): the agent runs the tools
  itself with `app/zltools/`, copies of Zerolag's own tool code with the same safety rules
  (public addresses only, size caps, page-extraction defences, the safe calculator). A drift
  test (`templates/test_vendored_tools.py`) fails if a copy differs from Zerolag's. `web_search`
  uses `SEARCH_PROVIDER` (`searxng`, the default, or `tavily`), `SEARXNG_URL` (default
  `http://searxng:8080`) and the optional `TAVILY_API_KEY` fallback.

The package's `docker-compose.yml` runs the agent (on `127.0.0.1:8000`) plus its own SearXNG
(the same pinned image and `settings.yml` as Zerolag's, internal only, with a secret generated
at start unless `SEARXNG_SECRET` is set):

```bash
cp .env.example .env     # MODEL_API_KEY, AGENT_API_KEY; optionally TAVILY_API_KEY
docker compose up --build
```

### What Zerolag can build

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

Levels 1–9 are built; the order and status of every level is in
`docs/agent-builder-capability-levels.md`.

### What's beyond it

Ask for more and the builder says "I can't build that yet", lists what it can build, and offers
the closest version it can. Not yet:

| Feature | Arrives in |
| --- | --- |
| Organisations, departments and sharing | Level 10 |
| Teams with agents outside Zerolag | a later release |
| Finding new skills on its own | a later release |
| Voice agents | a later release |

In the app, those areas (an agent's Skills tab,
and Integrations) show a "coming in a later level" panel. Test, Deploy, Activity, Versions,
Usage and Settings all show real data, or an honest empty state.

### Develop and test the app

```bash
cd apps/studio && npm install
npm run dev                          # http://localhost:3000, against an API on :8000
npm run lint && npm run typecheck
npm test                             # vitest
npm run e2e                          # Playwright: desktop, tablet and mobile
```

`npm run e2e` starts three servers of its own and never reuses running ones:

| Port | Server |
| --- | --- |
| 4010 | `e2e/mock-anthropic.mjs`: a scripted stand-in for the Anthropic Messages API |
| 8100 | the Zerolag API on its own database `zerolag_e2e` (created if missing), pointed at the mock |
| 3100 | Next dev, rewriting `/api/*` to :8100 |

So e2e runs make no real model calls and never touch the Docker stack. The mock also stands
in for SearXNG (`GET /search`; the e2e API has `ZEROLAG_SEARXNG_URL=http://localhost:4010` and
an empty `TAVILY_API_KEY`), so a tool agent's `web_search` goes through the real tool gateway
without leaving the machine (`e2e/tool-agent.spec.ts`). Postgres must be up
(`docker compose -p zerolag up -d postgres`). The full-route sweep (axe, console errors, overflow)
writes screenshots of every route, 3 viewports, light and dark, to `apps/studio/screens/`
(git-ignored).

## Develop

This section is for working on Zerolag's own code. To just use Zerolag, "Run locally" above is
all you need. [CONTRIBUTING.md](CONTRIBUTING.md) has the rules for pull requests.

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/) (Python 3.12 is installed by uv) and
Node 22.12 or newer for the Studio.

```bash
cp .env.example .env                              # ANTHROPIC_API_KEY, ZEROLAG_SECRET_KEY
docker compose -p zerolag up -d postgres testdb   # dev database (:5432) and test database (:5433)
uv sync
(cd apps/studio && npm install)
```

Run the API from source, with reload:

```bash
uv run --package zerolag alembic -c services/zerolag/alembic.ini upgrade head
uv run --package zerolag uvicorn zerolag.app:create_app --factory --reload
```

An API started this way can't run agents: **Test and Deploy need the compose stack**
(`docker compose -p zerolag up -d --build`), whose `api` container is on the `zerolag_agents`
network that compose makes, where agents are reached by container name. Web search doesn't work
either: SearXNG has no host port, so set `TAVILY_API_KEY` or use the compose stack. Uploaded
knowledge files go to `data/knowledge/` (git-ignored).

The Studio (`apps/studio`, see "Develop and test the app") runs with `npm run dev` against an API
on :8000.

### Checks and tests

```bash
scripts/check        # everything: ruff, service, knowledge, ontology and template tests, Studio lint, typecheck and tests
scripts/check py     # the Python half
scripts/check ui     # the Studio half
```

- Service tests run on the `testdb` container (port 5433, data in memory) with 8 workers. Each
  work tree gets its own `zerolag_test_<id>` database, so several runs can go at once.
- Knowledge and ontology tests use `zerolag_knowledge_test` on the dev Postgres (port 5432),
  created on demand. Tests that need the downloaded document and embedding models are skipped
  unless `ZEROLAG_KNOWLEDGE_SLOW=1`.
- Template tests (`uv run pytest templates -q`) are the slowest step, several minutes.
- One service test file on its own: `cd services/zerolag && uv run pytest tests/test_x.py -q`. Plain
  `pytest` uses the `zerolag_test` database on port 5432, one test at a time; set
  `ZEROLAG_TEST_DATABASE_URL` to use another.

The dev Postgres creates `zerolag_test`, `zerolag_eval`, `zerolag_knowledge_test` and
`zerolag_dbos` from `deploy/postgres/init.sql`, but only on a fresh volume (`zerolag_dbos` and
`zerolag_knowledge_test` are also created on demand). If your volume is older and `zerolag_test`
or `zerolag_eval` is missing, create it, for example
`docker compose -p zerolag exec -T postgres createdb -U zerolag zerolag_eval`, or wipe the volume
with `docker compose -p zerolag down -v` (this deletes your local data).

Live tests (opt-in; real calls: one Haiku call through the proxy, well under $0.01, an in-scope
and an out-of-scope builder turn, a few cents, and one full build of the refund agent, under
$0.25); the deploy test below additionally needs the Docker stack up:

```bash
docker compose -p zerolag exec -T postgres createdb -U zerolag zerolag_live
ZEROLAG_LIVE=1 ZEROLAG_TEST_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_live \
  uv run --package zerolag pytest services/zerolag/tests -m live -v
```

The deploy live test (`test_live_deploy_refund_agent`: build, deploy, REST, MCP, A2A, undeploy; under
$0.25) drives the running Docker stack at `http://localhost:8000` (so the agent container reaches
the gateway at `api:8000`) and needs `ZEROLAG_DOCKER=1` as well as `ZEROLAG_LIVE=1`. So do
`test_live_tools` (the tool gateway against real SearXNG and public pages; no model calls) and
`test_live_build_research_agent` (a research agent: the plan has `web_search` and `read_page`,
every case passes, a Test-session run answers with a URL, Activity shows its tool calls; under
$0.50). `test_live_build_task_agents` (a research and a batch agent: run a task on each in the
Try tab, simulate a restart mid-task and check it resumes, Runs lists the tasks, Usage shows
their spend; under $2) needs both too.

Give live runs their own database (`ZEROLAG_TEST_DATABASE_URL`, as above) so they never share
`zerolag_test` with a default run going on at the same time.

### Using the gateway with the Anthropic SDK

Sign up (the session cookie is saved to `cookies.txt`), then create a model token with that cookie. The `zlm_` token in the reply is shown once:

```bash
curl -s -c cookies.txt -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"a-long-password"}' \
  http://localhost:8000/api/auth/signup
curl -s -b cookies.txt -H 'Content-Type: application/json' -d '{"name":"dev"}' \
  http://localhost:8000/api/model-tokens
```

Use `/api/auth/login` with the same body (and `-c cookies.txt`) if the account already exists. Then:

```python
import anthropic

client = anthropic.Anthropic(
    base_url="http://localhost:8000/gateway",
    api_key="zlm_...",
)
client.messages.create(
    model="claude-haiku-5-5", max_tokens=16, messages=[{"role": "user", "content": "Say ok"}]
)
```

The gateway lives at `/gateway/v1/messages` (SDK `base_url`: `http://localhost:8000/gateway`). The path names the API format, not a provider — the `model` field picks the provider. The older `/proxy/anthropic` path still works as an alias.

Haiku and Sonnet only for Claude; Opus is restricted and refused. Today's spend: `GET /api/usage/today`.

### Using other models

Model ids are `provider/name` (for example `openai/gpt-6-luna`); bare Claude names such as `claude-haiku-5-5` still work. `GET /api/models` shows which models are available. To add OpenAI, or another provider, put its key (`OPENAI_API_KEY`) in `.env`, then run `docker compose -p zerolag up -d --build`.

```python
client.messages.create(
    model="openai/gpt-6-luna", max_tokens=16, messages=[{"role": "user", "content": "Say ok"}]
)
```

Moonshot, Qwen and Groq models ship disabled until their prices are verified. Claude-only features that another model cannot honour are refused with a 400 `invalid_request_error`. When a provider reports no token counts, Zerolag records an estimated usage and flags it as estimated.

### Tools (Level 2)

Agents can call five tools through Zerolag's tool gateway, `POST /tools/{name}`. Every call is
metered and counts toward the same daily cap as model calls.

| Tool | Input | Returns |
| --- | --- | --- |
| `web_search` | `query` (1–400 chars), `num_results` (1–10, default 5) | `results` (`title`, `url`, `snippet`); the reply's `provider` says who answered |
| `read_page` | `url` | `url`, `final_url`, `title`, `text`, `truncated` |
| `fetch_json` | `url`, optional `query` (flat string/number/boolean values) | `status`, `json` |
| `calculator` | `expression` (up to 200 chars) | `result` |
| `datetime_now` | optional `timezone` (IANA name), or `convert` (`time`, `from`, `to`) | `now`, `timezone` or `converted`, `timezone` |

Limits (for most agents; long-running agents get more, see "Long-running agents"): 10 tool calls per run (a run is the `X-Zerolag-Run-Id` header, 1–64 characters of
`A-Za-z0-9_-`; without it each call is its own run), 120 calls per minute (per agent for agent tokens, per token for dev and
preview tokens), 20 seconds per call. `read_page` fetches at most 5 MB and returns at most 100 KB of text; `fetch_json`
accepts at most 256 KB; at most 3 redirects are followed. Past a limit the gateway answers 429,
and when the daily cap is reached it says "You've reached your daily spending limit of $X. It
renews at 00:00 IST on 16 Dec (in 3 h 12 m)." (a deployed agent over its share gets "Deployed agents
have used their share of today's limit ($X). It renews at ..." instead).

Safety rules, in plain words:

- **Public addresses only.** Zerolag opens only http/https on ports 80 and 443, and refuses
  localhost, private networks, link-local, cloud-metadata and similar addresses, names without a
  dot, and `.local`/`.internal`/`.localhost` names. Every DNS answer and every redirect hop is
  checked, and the connection goes to the address that was checked. A refused address gives
  "That address isn't public, so Zerolag won't open it."
- **Read-only.** The tools only read: no POST, no logins, no cookies.
- **Page text is data.** What a page or search result says is returned as data for the agent to
  read. It is never an instruction to Zerolag.

A tool failure is a normal reply: HTTP 200 with `ok: false` and a plain `error` sentence. HTTP
errors are only for auth (401), an unknown tool (404), a tool the token may not use (403), bad
input (422), a request body over 64 KB (413, "That request is too large.") and limits (429). A `dev` token (from Settings) may call every tool.

**Search.** `web_search` uses SearXNG, which runs in the compose stack (internal only, no key,
free). Tavily is an optional paid fallback: set `TAVILY_API_KEY` in `.env`, then
`docker compose -p zerolag up -d --build`. It is used only when SearXNG fails, times out or finds
nothing. With no key and SearXNG down you get "Web search isn't available right now." A Tavily
search costs `ZEROLAG_TAVILY_COST_USD` (default `0.008`, i.e. $0.008 per search, from Tavily's
pricing page, checked 2026-11-28).

Call a tool with a dev token (see "Using the gateway with the Anthropic SDK" for creating one):

```bash
curl -s -H "Authorization: Bearer zlm_..." -H 'X-Zerolag-Run-Id: my-run-1' \
  -H 'Content-Type: application/json' -d '{"query":"open source agent builder"}' \
  http://localhost:8000/tools/web_search
# {"ok":true,"result":{"results":[...]},"provider":"searxng","cost_usd":0.0,"latency_ms":...}
```

**Costs.** SearXNG, `read_page`, `fetch_json`, `calculator` and `datetime_now` cost $0; only a
Tavily fallback search has a cost. Tool calls appear on the Usage page as the **Tools** source
(and in `GET /api/usage` as `bySource` `tools`, with a per-tool `byTool` list).

### Known limits

Every in-flight call passes the daily-cap and agent-RPM checks before any of them is recorded. N parallel calls can therefore overshoot the cap by up to N calls' cost, and the RPM limit is not enforced within a parallel burst. A per-owner reservation is planned for a later level.

Tool calls: the per-minute and per-run limits hold under bursts (each admitted call is counted before the next is checked). The daily cap can still be overshot by the cost of Tavily searches that are in flight when it is reached. A Tavily reply with 0 usable results is recorded at $0, though Tavily may bill it.
