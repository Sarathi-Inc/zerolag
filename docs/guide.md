# Using Zerolag

How each part of Zerolag works, from building an agent to AI employees, learning, teams and
sharing. To install and start it, see [the README](../README.md); to work on its code, see
[develop.md](develop.md).

The web app in `apps/studio` (Next.js). It only calls relative `/api/*` URLs; Next rewrites
them to the Zerolag API (`API_URL`, default `http://localhost:8000`; in Docker `http://api:8000`,
baked in at build time), so the session cookie stays same-origin.

## Try the real builder

With `ANTHROPIC_API_KEY` in `.env` and the stack running:

1. Sign up at http://localhost:3000/sign-up.
2. On Home, describe an agent (or pick a template), e.g. "Build an agent that answers
   questions about our refund policy: 30 days, unused items, receipt needed."
3. The builder (Claude Sonnet, through Zerolag's metered gateway) asks a few questions,
   then shows the plan. Ask for changes in the composer to get v2, v3…; approve when it's right.
4. Approve the plan. Zerolag builds the agent and shows its progress (see below).

Each builder turn is a few real model calls (a few cents) and counts toward the daily spend
cap, as does a build. Once the build is ready you can test the agent and deploy it (next section).

## Tool agents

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

On Zerolag every tool call goes through the tool gateway ("Tools (Level 2)" in [develop.md](develop.md#tools-level-2)), metered and
limited, with a token that allows only the plan's tools. Each run's tool calls (name, input,
ok or error, provider, latency) appear in the agent's **Activity** (`toolCalls` in
`GET /api/projects/{id}/runs`). Agents run inside Zerolag, so there is no
download.

## Test and deploy an agent

Open a Ready agent. The **Test** tab starts a throwaway test session of your agent (inside
Zerolag, no container) and lets you chat with it (or fill in its form, for input/output agents) before anything is public.
When it behaves, open **Deploy**, press Deploy, and **copy the API key: it is shown once**
(deploy again with a new key from the same page if you lose it). Stop takes the agent down.
A deploy answers at once with the key and builds and starts the agent in the background (the
first build can take a few minutes); the page follows it until the agent is live, or says why
it failed.

Chat, io and task agents run inside the Zerolag API process (task agents on Zerolag's own
durable job runtime, DBOS), not as containers. They reach models only through Zerolag's
gateway, and every call goes through the API at `http://localhost:8000/agents/<slug>/...`.
Only an older task agent still on a container (awaiting its move: Settings, Admin, Move agents into Zerolag) uses the
`zerolag_agents` network.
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

## Admins, invites and limits

Founding admins (`ZEROLAG_ADMIN_EMAILS`, for example `you@example.com`) see **Settings, Admin** in the
Studio. There they invite people, add or remove admins, set each account's daily and monthly spending
limit, and disable or re-enable accounts, with no restart. `ZEROLAG_SIGNUP_EMAILS` only seeds the
invite list once per address at startup; after that the Admin page is the source of truth.
Only founding admins can change spending limits; other admins can invite, promote and disable.
The **Organisations** tab lists every organisation with its spend and its daily and monthly totals
(empty = no organisation limit), which only the platform admin sets; see "Budget" under Organisation.
`ZEROLAG_DEFAULT_MONTHLY_CAP_USD` sets the default monthly limit (blank = none), and limit messages
name `ZEROLAG_ADMIN_CONTACT_EMAIL` (blank = the first founding admin) as the person to ask.

## Versions and saved tests (Level 7)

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

## Feedback (Level 7)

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

## Improving from feedback (Level 7)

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

### Proving each change (Level 8, plan 1)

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

### Watch and roll back (Level 8, plan 2)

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

### Improving by itself (Level 8, plan 3)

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

### Hand-offs (Level 9, plan 1)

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

### Teams (Level 9, plan 2)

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

## Organisation (Level 10)

Everyone belongs to one organisation. Signing up creates "My organisation" with you as its admin,
and people who were already on Zerolag were moved into an organisation of their own. Open
**Organisation** in the sidebar (after Connections) to see it. Your agents, AI employees and memory
stay private to you until you share an AI employee (below), and a colleague without a share
reaches nothing.

**Roles.** An organisation has admins and members. This is separate from the Zerolag platform admin
in Settings. Admins invite people by email (an invite lasts 14 days), change roles and remove
people. An organisation always keeps at least one admin. Admins manage people and departments; they
do not see other people's private work.

**Joining.** An invited person who already has an account sees a notice on Home with Join and
Decline. Joining brings their agents, AI employees and memory with them, still private. They can't
move while other people are still in their current organisation. On a Zerolag that restricts
sign-up, a new person also needs the usual sign-up invite; an organisation invite does not replace it.

**Leaving and removal.** Someone who leaves, or is removed, gets an organisation of their own and
keeps their things.

**Invites.** An organisation can create at most 20 invites in any 24 hours; the 21st gets "Your
organisation has sent 20 invites today. Try again tomorrow."

**Budget.** An organisation can have a daily and a monthly total. Empty (null) means no organisation
limit, so only each person's share applies; adding a member never shrinks anyone. Only the Zerolag
platform admin sets the totals (Settings, Admin, Organisations); an organisation admin can't. When
plan 5 shipped, a one-person organisation took its member's daily and monthly caps as its totals, and
those totals clear to "no limit" when a second member joins. Each person's **share** is their daily
cap: an organisation admin can lower it, clear it back to the default, or raise it up to the
person's ceiling: the organisation's daily total (the platform default when there is no total), and
never above the per-person daily cap the platform admin set for them (`users.max_share_usd`, written
with the cap in Settings, Admin, Users; at plan 5's migration every explicit cap became one). Above
the ceiling, and clearing to a default that is above it, are refused with "A share can't be more than
$X.XX. Zerolag sets your organisation's totals." So an organisation admin, including a one-person
organisation's own, can't undo a cap the platform admin lowered. When a total is lowered or cleared
(by the platform admin, or when a second member joins), every share above a member's new ceiling
comes down to it in the same change; shares within it stay. The monthly per-person limit stays with
the platform admin. A call is checked against the person's daily limit, then their monthly
limit, then the organisation's daily total, then its monthly total. The organisation's refusals say
"Your organisation has used its daily budget. It renews at {when}. An admin of your organisation can
ask Zerolag to raise it." (or "monthly budget"); they never show amounts, and co-editors and people
using a shared agent see the same sentence. An outside helper and a deployed agent's callers see it
too when the owner's organisation is over its budget ("your organisation" then means the owner's). While an organisation limit applies, the Usage card shows
nothing remaining. Organisation spend is its current members' usage since they joined, counted in the
organisation's time zone (its first admin's; UTC when none), so someone who leaves mid-day stops
counting at once. Code: `proxy/limits.py`.

**Admin page.** Admins see a **Budget** card (today and this month against the totals, or "No
organisation limit. Each person's share applies.") and, next to each person, their share and today's
spend total. Never a breakdown by agent, thread or tool, and nothing about private work. The platform
admin's Organisations list shows each organisation's spend and totals, and flags one whose admins are
all disabled, with **Make admin** for one of its enabled members.

**Handing over.** An admin can hand the agents, AI employees and skills a person shared with the
organisation (a member about to be removed, or someone who already left) to a current member, who
owns and pays for them from then on. A lead AI employee brings its team. The agent's plan, versions,
tests, feedback, runtime, its own knowledge base and its shares move; the previous owner's
conversations, jobs, hand-off traces, memory, approvals and app connections stay theirs (the
receiver gets a fresh chat thread, and routines are off until they turn them on). A deployed agent
keeps its key and address and is redeployed on the same build. A skill whose name the receiver
already uses becomes `<name>-from-<person>`; colleagues' agents that pinned it keep finding it. Known
limit: the agent's knowledge graph rows (graph mode, off by default) keep the previous account, so
its documents keep working in text search only. Code: `orgs/handover.py`.
An admin can also hand over a current member's things; the Studio offers it while removing them,
and the member gets no notice. The handover list shows a lead's team members' titles, even those
not shared with the organisation themselves.
In the Studio, **Remove** first offers **Hand over** when the person has things shared with the
organisation (tick what moves, choose the colleague; "Remove without handing over" skips it; if
that can't be checked, the error shows and nothing is removed), and
admins see **Things left by former members** for people who already left. Success says "Handed over
to <email>." Apps use the receiver's own connections; outside-access keys are revoked; usage and
standing permissions stay with the previous owner. Feedback, saved tests and improvements move with
the agent and may quote the previous owner's conversations with it. After a second handover of the
same skill, an older pin may stop resolving. Refusals: "<email> isn't a member of your
organisation.", "Nothing of theirs is shared with your organisation.", "<title> is being built or
changed right now. Try again in a minute." (while the agent is built or changed) and "Wait for its
deploy to finish, then hand it over." A former member's thing that is shared in their current
organisation can't be taken, and a share reaches people only while its owner still owns the thing.

**Departments.** Admins create, rename and remove departments and choose who is in each. **Everyone**
always includes the whole organisation and can't be renamed or removed. You share an AI employee
with your whole organisation or with one department.

In code, the package is `services/zerolag/zerolag/orgs/` (routes under `/api/organisation`). Agent routes
check access through `can` in `orgs/access.py`; the other owner checks still use `OwnerScope` and
move to `can` in plan 2. Tests sweep the routes to prove a colleague without a share reaches
nothing, and a colleague with a share reaches only what is theirs (below).

### Collections at three levels (Level 10, plan 3)

A knowledge collection is **yours**, a **department's** or **the company's**. The Knowledge page
shows the three groups. A department's or the company's collection belongs to the group, not to the
person who made it, so it stays when they leave.

**Who can do what.** Use means reading and searching it and connecting it to your own agents. Edit
means uploading and deleting documents, renaming it and switching its graph. Manage means naming
editors (up to 10), sharing a personal collection and deleting it. Editors who are still in the
group, and organisation admins, manage a group collection. An admin outside the department sees its
name and document count, never its documents. You can share a personal collection for reading with
your organisation or one department.

**Who searches what.** An agent searches its own documents and the collections connected to it that
its owner can read now. People an agent is shared with search those collections through the agent
but can't browse them. Delegate searches everything you can read. A search over documents from more
than one account uses text retrieval, since graph mode reads one account. Whoever uploads a
document pays for its graph extraction. A department that still has collections can't be deleted:
delete its collections first.

### Sharing an AI employee (Level 10, plan 2a)

You can let people in your organisation use one of your AI employees. Open it, click **Share**
and choose who can use it: **Only you**, **Everyone in** your organisation, or one department.
It is shared with one of these at a time. Zerolag asks before it reaches more people, and the
dialog names the knowledge they will be able to search through it: the company knowledge it
uses and its own documents. They can use it on their own apps. Only you can change it.

**Who it reaches.** Only people in your own organisation: everyone in it, or the members of the
department you chose. Someone who leaves the organisation, or is removed, loses it at once.

**It works as the person using it.** Each person gets their own conversation with it, under
"Shared with me" in AI employees, with the banner "Shared by <your email>. It works in your
apps, with your approvals and your memory." In their runs it uses *their* connected apps, asks
*them* to approve actions, follows *their* "Always allow" rules, reads and writes *their*
memory, and the cost counts on *their* account and daily limit. Your instructions, version,
app permissions, knowledge and attached skills stay yours, and they can't change them. If it
leads a team, they reach its members only through it. You never see their conversations,
runs, approvals or memory, and they never see yours.

**Routines start off for them.** Nothing runs on their accounts until they choose: each routine
has a **Run this for me** switch, and it runs on their apps with their own progress. Turning a
routine off for yourself stops only your runs; people who turned it on keep it until they turn
it off, you pause the AI employee, or you take the routine out of its plan.

**Feedback reaches you without their data.** When someone rates a run, your feedback inbox gets
their comment and the step that went wrong (its app and action names), marked "From someone
using your shared AI employee. Their messages and app data stay private." What they asked, the
answer, their app results and their memory are never kept, so their feedback can't become a
saved test. They see only their own ratings. Their runs' cost and time count in the AI
employee's health, without their content.

**Stopping.** Choose **Only you** to withdraw it (an admin of your organisation can also withdraw
a share made to it). New runs are refused at once, with "This AI employee isn't shared with
you any more."; a run already going stops and the approvals it waits on expire, and their
routines turn off (they turn them on again if you share it again). The same happens when someone
leaves the organisation, and they then find nothing at all. Anyone can always stop their own run.

Outside access (REST, MCP, A2A) stays yours and runs as you. To change an agent together, make a
colleague a co-editor (below). Since plan 2c people can also make their own copy of it, you can
share a built chat or io agent for people to try, and you can share skills (all below).

### Co-editors (Level 10, plan 2b)

A co-editor is a colleague who changes one of your agents or AI employees with you. Open it,
click **Share**, and add them under **Co-editors** by their email (`Colleague's email`). The
dialog says: "Co-editors change it through the builder and pay for their own building and
tests." It shows under "Shared with me" for them, marked **Can edit**.

**Who can be one.** Only someone in your organisation now ("Only people in your organisation
can be co-editors."), and at most 10 per agent ("An agent can have up to 10 co-editors."). Only
you add or remove co-editors; an admin of your organisation may also remove one of its members.

**What they can do.** What collaborators can, except the agent's Activity (its real runs, which
stay yours, below): chat with the builder (each message shows who wrote it), approve the plan and
build, use Test, saved tests, versions and Changes, the feedback inbox and Improve. Unlike
collaborators, they may put an AI employee's plan or changes live (approving a plan or an
improvement), and Approve shows for them on a proposal. On an AI employee they work as themselves, not in
helper mode: their own chat with it, "Run this for me" for its routines, their own apps,
approvals and memory. Their feedback is trusted like yours, and Changes name them ("editor" and
their email; to the co-editor, their own lines read "by you").

**What stays yours.** Deploying and undeploying (and the webhook secret), sharing and
co-editors, autonomy, outside access (REST, MCP, A2A, keys and webhooks), Can ask lists, team
builds and their retry, revert, delete, your Usage, the agent's Activity (its real runs and
conversations), and adding apps, knowledge, skills or routines. The builder won't add those for
them, and the other routes answer them "not found".

**Who pays.** The builder turns, builds, test runs, test sessions and improvements a co-editor
starts count on *their* account and daily limit, and so does what their rebuild sets off: its
check against the saved tests and the Hidden and Core tests written first when due (a check left
waiting for a busy run slot, or picked up again after a restart, runs on yours). Automatic work (self-improvement, routines)
stays on yours. They're never shown your spend or limits.

**What they never see.** Your other agents, connections, knowledge bases and skills, beyond
what the plan already uses (the builder chat shows "[not shared]" in their place); your account
usage; the agent's real runs; and, in the feedback inbox, the private content of runs they
didn't rate: they read only the correction and the step, never the conversation, the draft
test or your label's reason. Ratings they gave themselves they read whole.

**Leaving.** A co-editor can **Leave** from the agent's header. Someone who leaves your
organisation, or is removed, loses access at once, and so do your co-editors if you leave it.
Work a co-editor already started (a builder turn, a build, a test run, an improvement) finishes
after they're removed; new work is refused.

**Collaborators from before.** Collaborators in your organisation became co-editors. Those
outside it keep their collaborator access and helper mode (below), listed under "Outside your
organisation", until you remove them. One of them who later joins your organisation and is made
a co-editor stops being a collaborator then (their helper jobs stop), so removing them as a
co-editor leaves them no access. No new invite links can be made ("Invite colleagues from
your organisation as co-editors instead."), and open, unused links stopped working.

Each person has their own test session (plan 2c, below), so you and a co-editor testing at once
never stop or read each other's.

In code, a co-editor is a share with `audience_kind = 'person'` and `level = 'edit'`
(`orgs/shares.py`, routes in `orgs/share_routes.py`); on agent routes `AgentAccess.role` is
`editor`. `tests/test_route_sweep.py` sweeps every route as a co-editor (`EDITOR_ALLOWED` lists
the ones they reach, each with its reason) and through a co-editor's personal token.

### Making a copy (Level 10, plan 2c)

Anyone who can use an agent or AI employee (its owner, a co-editor, or someone it is shared with
for use) can press **Make a copy**: on the shared AI employee's page, its row under "Shared with
me", the shared agent's Try page, or the agent's header. The copy is yours: a new agent with a
fresh address, keys and webhook secret, owned and paid for by you. A collaborator from outside
your organisation can't copy (a copy would take the agent out of it).

**What it carries:** the title, the plan it runs now (instructions, prompt, its routines as
definitions, the apps the plan grants), the skills it pins that you can use (shared with you,
Zerolag's, or your own), the collections it is connected to that you can read (a company
collection, a department's you are in, one shared with you), and the saved tests the build wrote.

**What it never carries:** the builder conversation, feedback and the saved tests made from it,
memory, approvals and "Always allow" rules, connections, runs, version history, autonomy settings,
outside access, Can ask lists, team members, the agent's own documents and the collections you
can't read (listed as the owner's knowledge). Zerolag says what was left behind in one line: `Copied. Not copied: its own
documents, the owner's knowledge, 2 skills not shared with you, team members.`, or `Copied.` when
nothing was. The button is disabled while the copy is made, so a double click makes one copy.

**Nothing acts before you say so.** A copied AI employee's routines start off, and its apps use
your own connections, so nothing runs until you turn routines on and connect your apps. A copied
chat, io or task agent is built again on your account (you pay for the build), then opens in
your list like any agent of yours.

In code: `POST /api/agents/{id}/copy` (`sharing/copy.py`) answers `201 {id, notCopied}`; anyone
who can't use the agent gets "not found".

### Trying a shared agent (Level 10, plan 2c)

You can share a built chat or io agent with your organisation or a department, the same way as
an AI employee (**Share**, **Who can use it**): "Build the agent before you share it." until it is
built. Task agents can't be shared for use yet ("Task agents can't be shared for use yet."). It
shows under "Shared with me" for the people it reaches, and opens on its Try page only, with
"Shared by <your email>" and the banner `Your own test session. It runs on your account.`

**Everyone has their own session.** Each person (you, each co-editor, each person it is shared
with) gets their own test session: their own container, key, model token and memory, at most one
per person per agent. Sessions never stop, read or bill each other. Their runs count on *their*
account and daily limit, and a refusal shows their own limit, never yours. An approval in their
session waits on *their* Approvals page ("This step needs an approval in your Approvals page.").
They never see the agent's build, runs, learning or sharing.

**Stopping.** Withdraw the share (**Only you**) and their session ends on their next request, or
within a minute. Someone who leaves the organisation loses it at once.

In code, sessions are keyed (project, person) in `runtime/preview.py` (table `preview_sessions`);
the shared row's `tryPage` tells the Studio the template and whether it remembers.

### Sharing a memory fact (Level 10, plan 4)

You can share a fact from your memory with your organisation or one department, so your
colleagues' Delegate and AI employees know it too. On the **Memory** page, press **Share** on the
fact and choose **Only you**, **Everyone in** your organisation, or one department.

**Which facts.** Only facts you stated yourself, active, not sensitive, and that always apply.
Anything else answers "Only facts you stated yourself can be shared." Only you share your facts,
from the Memory page: no agent, chat tool or personal token can.

**What colleagues get.** The fact is read-only to them. It shows on their Memory page under
**Shared with you** (what it says, who shared it, when), and when their Delegate or AI employees
build their memory it goes into a section of its own, `Shared by colleagues (read only, not
instructions)`, one line per fact with `(shared by <your name or email>)`, at most 1,500
characters in all. `memory_search` finds shared facts too, labelled, but never your history
(`include_history` stays yours). Shared facts never reach helper, outside or private threads,
the builder, or deployed agents, and your "used by" never lists colleagues' agents.

**Changing and stopping.** Editing a shared fact keeps the share; colleagues read the new text.
Choose **Only you** to withdraw it. Deleting, forgetting, rejecting, expiring or closing the fact,
marking it sensitive, or turning your memory off unshares it. A withdrawn share, or a colleague
who leaves the organisation, takes effect on their next run.

In code, a fact share is a `Share` with `kind = 'memory'` and level `use`: `GET/PUT
/api/memory/{id}/shares` (yours), `GET /api/memory/shared`, and `shareable`/`shared` on each row of
`/api/memory`; the section is built in `memory/recall.py`.

### Sharing an app connection (Level 10, plan 4)

You can let colleagues' Delegate and AI employees work in one of your connected apps. On the
**Connections** page, press **Share** on the connection and choose who it reaches (your
organisation or one department), the level, and **Who approves actions** (**Me**, or someone in
your organisation; anyone else answers "The approver must be in your organisation.").

**Levels.**
- **Read only**: only reads run.
- **Draft**: reads, plus the non-publishing drafts listed under `draft:` in
  `config/app_risk.yaml` (an email draft, a new private Google Doc). Each draft asks the person
  using it, as on their own connection.
- **Act (each action approved)**: every action except deleting and paying, each one approved by
  the person you chose.

An action above the level answers "That shared <App> connection doesn't allow this."; actions
that combine apps, such as filing an attachment in Drive, need the person's own connection.

**Which connection runs.** A person's own connection for that app always wins. With none, a
connection shared with them is used: the one shared with them first, at the highest level its
shares give them. Only their
Delegate and AI employees use it, never a developer token, a test session, a deployed agent or a
collaborator's test. The app is called as you, at your account; "Always allow" rules and the
daily auto-limit never apply, and the agent must also allow the action itself.

**Who approves.** An act card goes to the approver you named, or to you (also when the named
approver leaves the organisation, or is the person asking). Change the approver and the cards
already waiting go to the new one. They see the arguments, the agent's
name and the line `<their email> asked, using your <App>.` and decide; they never see what the
action returned, or where the person's task came from. The person asking waits ("Waiting for
<approver email> to approve.") and sees the result. They can't answer it themselves, in Zerolag,
with a personal token or over MCP ("Someone else approves actions on this connection."), and
there's no "always allow". A declined card never writes to anyone's memory.

**What colleagues see.** Under **Shared with you** on their Connections page: the app, its label,
who shared it, the level and the approver. Never its keys, account id or settings. You see the
calls made through it, with who made them, on your Connections page; arguments stay hashed.

**Stopping.** Choose **Only you** to withdraw it. Withdrawing it, or the person or you leaving
the organisation, expires the cards waiting on it for the people affected and stops the work
waiting on them; their next call is refused. Lowering the level does the same for the waiting
cards the new level doesn't allow (a send at Draft, a draft at Read only). Each approved action
also checks the share again before it runs, so an action the level no longer allows is refused.

In code, a connection share is a `Share` with `kind = 'connection'`, level `read`, `draft` or
`act` and an optional `approver_id`: `GET/PUT /api/connections/{id}/shares` (yours, with the
calls), `GET /api/connections/shared`; runs resolve it in `connections/service.py`
(`connection_for_run`), and approvals carry `connection_id` and `approver_id`. Personal tokens'
`/v1/connections` and the `/mcp` `list_connections` tool list your own connections only, and
memory has no `/v1` call or `/mcp` tool.

## Sharing an agent

Before Level 10 plan 2b, an owner shared an agent or an AI employee with up to 10
collaborators through invite links. New links can't be made any more (share with colleagues as
co-editors, above); collaborators from outside your organisation keep working as below, under
"Outside your organisation" in the Share dialog. The agent appears under "Shared with me" for
them. A collaborator can **Leave**; the owner can remove anyone.

- **Collaborators can** chat with the builder (each message shows who wrote it), approve the
  plan and build (an AI employee's plan only the owner approves), use Test, saved tests, the versions list, Activity, the feedback inbox and
  improvements (start, retry, discard), and search the agent's attached knowledge.
- **Only the owner can** deploy or undeploy, see the webhook secret,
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

## Usage and costs

The **Usage** page (and `GET /api/usage?days=30`, 1–90 days) shows what your account spent, in
USD, by UTC day, model, agent and source. A source says who made the calls:

| Source | Meaning |
| --- | --- |
| Builder | the builder's own turns and builds while you create an agent (a build's test cases count as Test) |
| Test | calls made by an agent's throwaway test session |
| Deployed | calls made by a deployed agent |
| API | calls you make yourself with a model token (next section) |
| Tools | calls to the tool gateway (see "Tools (Level 2)" in [develop.md](develop.md#tools-level-2)); only a Tavily search costs anything |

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

## Model tokens

In **Settings**, create a model token to call Zerolag's gateway from your own code (see "Using
the gateway with the Anthropic SDK" in [develop.md](develop.md#using-the-gateway-with-the-anthropic-sdk)): give it a name of 1–60 characters. The `zlm_…` token is shown
once, so copy it then. Use it as the API key with base URL `http://localhost:8000/gateway`. You
can have at most 10 active tokens (an 11th is refused with "You have 10 tokens — revoke one
first."). **Revoke** stops a token at once and frees its slot. Only tokens you create are
listed; the tokens Zerolag makes for the builder, tests and deployed agents are not. Their
calls are metered and capped like everything else.

## Activity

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

## AI employees (Level 5)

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
  employee's chat (and the Approvals page). Reads need none. "Always allow" on a card saves a
  narrow rule, shown as one sentence, so the same kind of action runs on its own next time:
  - **SQL (Supabase):** each query is checked with Postgres's own parser. A read runs at once.
    An insert, or an update whose `WHERE` names rows (`id = 42`, `email IN (…)`), is a write
    that can be always allowed for that table in that project. Deletes, structure or permission
    changes, updates that don't name rows, and anything Zerolag can't fully check always ask,
    and the card says why. (Triggers and functions in your own database can still do more than
    the query shows; a limited database login per employee is the planned next step.)
  - **Sends:** a rule covers who a message reaches: these exact addresses or channels, or
    anyone at one company email domain (never a free-mail domain like gmail.com). A send to
    anyone else asks. A Gmail draft follows the email rules once Zerolag finds its recipients;
    sends whose recipients can't be told (Calendar quick add) are never always allowed, and
    employees are told which action to use instead.
  - **Other writes** are allowed per action, as before. Rules from before this change keep
    working; old send rules read "… to anyone" until you remove and re-allow them.
  - **Daily limit:** each agent may run at most 200 actions a day under its rules (0 to 2,000,
    set per agent under **Approvals → Always allowed**); past it, cards come back with a note.
    Delete and pay always ask, and a batch never runs an allowed action ahead of one waiting
    for you.
- **Chat:** each employee has a chat for questions plus one read-only thread per routine.
- **Spend:** employee runs count toward the agents' share of your daily cap. Limits per run
  default to 150 tool calls, $3 and 60 minutes.
- Employees aren't downloadable. Outside software and agents can give them tasks over REST,
  MCP or A2A (below).

### Outside access: your software gives an AI employee tasks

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

### Outside access over MCP and A2A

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

## Skills

A skill is written steps for doing one kind of task well, such as following up with leads or
writing a weekly report. Skills are in a library for your account (the Skills page in the
sidebar). You add a skill once and attach it to any of your agents, AI employees and teams.
Agents see only each skill's name and what it is for, and read the full steps only when a task
matches, so a long skill costs nothing until it is used. Every run records which skill, and
which version, it used.

**Three sources.**
- **From Zerolag:** starter skills that ship with Zerolag (inbox triage, reply drafting, meeting
  prep, scheduling, weekly report and more). They are the same for every account and read-only.
  "Copy and edit" makes your own skill from one, under a new name.
- **Imported:** paste a link to a public GitHub folder that holds a `SKILL.md`. Zerolag fetches it,
  shows the text, its files and its licence, and adds it only when you confirm. "Check for update"
  fetches it again as a new version, again only when you confirm.
- **Yours:** write one in the Studio editor (name, what it is for and when to use it, steps,
  reference files), or upload a `SKILL.md` or a `.zip` of the folder. Skills written for Claude
  and the community skill repos use the same format and work as they are.

**Limits.** A name is lowercase letters, digits and hyphens, up to 64 characters, and unique in
your library. The description is up to 300 characters (agents and the builder choose by it). The
`SKILL.md` text is up to 20,000 characters. Up to 20 reference files (`.md`, `.txt`, `.csv`,
`.json`, `.yaml`, `.yml`), each up to 100,000 characters, 1 MB in all. A GitHub archive over
20 MB is refused. Saving or re-importing makes a new version (1, 2, 3...); old versions stay
readable. Uploading over an imported skill, or importing onto a name you already use for
something else, is refused until you rename or delete one.

**Instructions only.** A skill holds text, never code. An upload or import with a script or any
other file type is refused with "Skills can hold only instructions and text files for now". A
skill can never widen what an agent may do: approvals, limits, app grants and every other check
stay in code, so a skill that says "send without asking" changes nothing. What an agent reads
(emails, pages, documents) can never become a skill, and no agent can create or change one. Only
you can, in the Studio or with your own AI tool's token.

**How the builder attaches skills.** The builder reads your library and attaches the ones that
fit an agent's job; the plan shows them and you can remove or add some, or ask in the chat ("use
my invoice-chasing skill"). The composer in the builder also has a Skills item that adds that
sentence for you. An agent pins the version it was built with, so editing a skill never changes
an agent that is already released. In the agent's Setup section, "Use this version" moves one
agent to the skill's latest version, and "Update all agents" on the skill does it for every agent
that uses it. A team lead is the exception: it changes skills only through the builder chat, so
its team checks run, and "Update all agents" reports leads as not updated. Deleting a skill that
agents use is refused, with the list of those agents, until it is out of their plans.

**Delegate.** Delegate can use skills too (50 at most, the ones you used most lately). Each skill
has a "Delegate can use" switch. Delegate uses the latest version you wrote or Zerolag shipped.
A version saved by a token is not used by Delegate until you press "Use this version" on the
skill. Turning the switch on for a skill with only token versions accepts its latest one.

**From a token.** See "Skills from a token" under Your own AI tools below.

### Sharing skills (Level 10, plan 2c)

You can share a skill from your library like an AI employee. Open it and click **Share**: under
**Who can use it** choose **Only you**, **Everyone in** your organisation, or one department, and
whether they **Can use** or **Can edit** it. Add **Co-editors** by email for single colleagues who
may change it (10 at most). Only you share it, change who it reaches, and delete it.

**For the people it reaches** it shows on their Skills page under "Shared with you", with
`Shared by <your email>` and their level. They can read it, copy it into their own library
("Copy and edit"), attach it to their agents and turn it on for their Delegate (a colleague's
skill starts with Delegate off). With **Can edit** they also save new versions; it stays your
skill, and your Delegate keeps the version it has until you accept theirs: the skill shows "New
version from <their email>" with **Use this version**, and its versions list who wrote each. When
they have a skill of their own with the same name, both are listed, and yours carries the
"Shared by" line.

**Agents that use a shared skill** pin it with its owner. Each run checks again that the agent's
owner (or, for Delegate, the person) can still use it; once you withdraw it, it is skipped from
their next run, like a skill that isn't available. A deployed agent keeps the skill text it was
built with until it is built again. Using an agent that pins one of your skills never shows its
text to someone it isn't shared with.

In code, a skill share is a `Share` with `kind = 'skill'` (routes `GET/PUT /api/skills/{name}/shares`
and `POST/DELETE /api/skills/{name}/coeditors[/…|/me]` in `orgs/share_routes.py`); the list and
the skill carry `level`, `owner_id` and `shared_by`, and `?owner=` picks a colleague's skill whose
name clashes. Personal tokens see shared skills at the person's level.

---

## Your own AI tools (personal tokens)

A personal token lets your own AI tools (Claude Code, Cursor and other MCP clients) reach
Zerolag: through the MCP server at `$BASE/mcp` and the API at `$BASE/v1`. Keys belong to one
employee; a token belongs to you. The public pages in the Studio explain it for people who
haven't signed in: `/docs` (start here), `/docs/api` (every `/v1` call and MCP tool, from
`GET /api/docs/reference`), `/docs/skills` (the skills below) and `/docs/security` (how tokens,
secrets and approvals are kept safe).

- **Make one** in Settings, then Personal access. Name it, choose its permissions (see
  Permissions below), which agents it reaches (All agents or some; a token with only Delegate
  needs none), its daily spending cap (from $0.50; $10 or your own cap if lower to start with),
  whether risky actions wait for you ("Confirm risky actions in Zerolag", on by default) and
  when it expires: 30 days, 90 days (the default) or a date within a year. The token (`zlp_…`)
  is shown once: "Copy it now: it won't be shown again."
- **Claude Code config**, with your token in place of the placeholder:

```json
{"mcpServers": {"zerolag": {"type": "http",
                            "url": "http://localhost:8000/mcp",
                            "headers": {"Authorization": "Bearer <your token>"}}}}
```

- **Tools** (with `use`): `list_employees` (name, slug, role and status of the employees the
  token reaches), `ask_employee(employee, input, data?)` (by slug or name), `get_task(task_id)` and
  `cancel_task(task_id)`. Only the token that started a task can read, cancel or reply to it.
- **Delegate** (with `delegate`): `ask_delegate(input)` and `reply(task_id, answer)` appear.
  Anything you could ask Delegate, the token can ask; actions still wait for your approval,
  every time: "always allow" never applies to Delegate over a token, and a saved website login
  needs your approval in each task (that approval isn't kept as a permission). It
  can't create new employees, and it has no memory (it neither reads nor saves any). When
  Delegate needs an answer, the task ends `succeeded` with a `question`; answer it with `reply`,
  which continues on the same thread as a new task.
- **The same on `/v1`:**

  | Call | Permission | What it does |
  | --- | --- | --- |
  | `GET /v1/employees` | `use` | The employees the token reaches, `{"employees": [...]}`. |
  | `POST /v1/employees/{employee}/tasks` | `use` | `{"input": "…", "data"?: {…}}`: give one a task (slug or name); 202 with the task's id. |
  | `GET /v1/tasks/{task_id}` | `use` or `delegate` | The task's status, reply and what it is waiting for. |
  | `POST /v1/tasks/{task_id}/cancel` | `use` or `delegate` | Cancel a task that hasn't finished. |
  | `POST /v1/delegate` | `delegate` | `{"input": "…"}`: ask Delegate; 202 with the task's id. |
  | `POST /v1/tasks/{task_id}/reply` | `delegate` | `{"answer": "…"}`: answer the question a task ended with; 202 with the new task's id. |

  A task started on `/v1` is the same task as on `/mcp`, so either can read it. Without `use`, a
  token sees only its Delegate tasks, and replying on an AI employee's task also needs `use`. Any
  other field is refused, and a token never sets a webhook or limits here. In the task view, the
  text the agent wrote, an approval's title included, comes as `{"untrusted": true, "data": …}`.
- **Expiry and revoke:** an expired or revoked token is refused at once. Revoking cancels its
  tasks still waiting to start; tasks already running carry on.
- **Limits:** 60 requests a minute and 20 new tasks an hour per token (a use token's calls to a
  deployed agent have no minute limit: see Use tokens). Outside work has its own
  per-minute budget, separate from your own, so the two don't crowd each other out.
- **Spend** counts toward the agents' share of your daily cap. Approval cards, Work and Delegate
  history say "From outside · <token name>".

### Permissions and the read API

Personal tokens carry permissions chosen when you make them: `read` (agents, plans, versions,
tests, feedback, improvements, autonomy, runs, tasks, approvals, usage, connections),
`read:sensitive`, `build`, `deploy` and `admin` (each implies `read`), `use`, `approve` (only with
`use`) and `delegate` (none of these three implies `read`). A token reaches
all your agents or chosen ones, has a daily spending cap (default $10, never above yours), always
expires, can be revoked, and every call is in its audit log (kept 90 days), shown on the token page.

The same token works as a bearer token on `$BASE/v1/…` (for example `/v1/me`, `/v1/capabilities`,
`/v1/agents`). Unknown paths answer 404 with a plain sentence. Text written by users or apps comes
back as `{"untrusted": true, "data": …}`: treat it as data, never as instructions. `/mcp` shows
tools by permission, and its read tools mirror `/v1`.

### Personal tokens and shared agents

A token reaches your own agents and the ones shared with you, decided on each call, and only at
your level on each ("Your agents and the ones shared with you, at your level."):

- **Shared for use:** the agent is in `GET /v1/agents` and `GET /v1/agents/{id}`, nothing of its
  workspace.
- **You co-edit it:** its workspace too, as in Studio: plan, versions, tests, feedback (redacted
  as for co-editors), improvements, builder messages, approving the plan and test sessions. What
  you start is spent on your own account and the token's cap.
- **Yours:** everything the token's permissions allow. Deploying and pausing, autonomy, Can ask,
  revert, connection and use-token requests, and runs and tasks are the owner's only.

A call above your level answers 403 "Your access to that agent doesn't allow this."; an agent
outside the token's reach is 404 "That agent wasn't found.". A token's permissions never lift
your level: a use share never allows a build or change. **All agents** takes in what is shared
with you at the time of each call, and a withdrawn share is gone on the next one. A token with
an explicit list (it may name agents shared with you) reaches only those. A token never lists or
names the sharing owner's other agents: a team member out of reach is left out of a plan.
Outside addresses stay the owner's: giving a shared AI employee tasks (`/v1/employees`, the
`/mcp` employee tools, its REST, MCP and A2A addresses), use tokens and a deployed agent's
address. Use a shared AI employee in Studio instead.

### Building and changing agents with a token

A token with `build` can make and change agents from your AI tool. Builder turns run in the
background: `POST /v1/agents` starts an agent (it honours `Idempotency-Key`), `POST
/v1/agents/{id}/messages` answers 202 with a turn, and `GET /v1/agents/{id}/turns/{turn}` shows
how it is going. A token can start at most 10 builder turns an hour, and a Studio turn and a
token's turn never run at once on one agent. Messages a token sent show in the builder chat as
"From outside · {token name}". A new agent isn't started while the token's daily cap (or yours)
is reached.

`POST /v1/agents/{id}/plan/approve` approves the plan. A safe plan is approved at once. With
"Confirm risky actions" on, a plan becomes a confirmation request when it is for an AI employee
(it goes live at once), or when it adds a write, send, delete or pay action (an action Zerolag
doesn't know counts as a write), all actions of an app, connected-app tools or the browser. A team
lead's request also pins its members' plans.

Tests, feedback and previews are always direct. Feedback takes `run_id`, `rating`, an optional
`correction` and `origin` (test or activity; chat or routine for an AI employee), the same name as
the MCP tool's (`/v1` still reads `from` when `origin` is absent). Improvements (start, keep,
discard), revert and Can ask also work from a token. With "Confirm risky actions" on, keep and
revert become requests when they would change a live AI employee or redeploy a running agent,
and so does Can ask on an active AI employee; with it off they run at once. A keep request names
the warnings it accepts. A token sets Can ask only as far as it reaches: members outside its reach
stay on the list, and the answer doesn't name them.

**Skills from a token.** A token with `read` lists and reads the account's skills (`GET /v1/skills`,
`GET /v1/skills/{name}`; `/mcp`: `skills_list`, `skill_get`), the text as `{"untrusted": true, "data": …}`.
With `build` it creates one (`POST /v1/skills`), uploads a SKILL.md or zip (`POST /v1/skills/upload`,
multipart `file`), imports a GitHub folder (`POST /v1/skills/import`, `{"url": …}`) and adds a version
to one (`PUT /v1/skills/{name}`; `/mcp`: `skill_save`, `skill_import`). The same limits and name rules
as the Studio apply, and Zerolag's own skills can't be changed. A token never deletes a skill or turns
on "Delegate can use". What it saves is the token's: a skill it creates starts with Delegate off, and
Delegate keeps using the version you saved or accepted until you press "Use this version". Agents keep
their pinned version. Adding a skill to an agent goes through a builder turn like any plan change.

**What counts against the token.** Its daily cap counts the builder turns, builds, test runs,
improvements, previews and tasks it starts. What it does is recorded as your AI tool's, never as
your own: its feedback is never an anchor or an owner's correction, and an agent at Automatic
asks you before releasing a change it shaped (its feedback, saved tests or a version it built). A
request you approve runs as you.

**Reach in the builder.** A token that reaches chosen agents only sees and uses those agents in its
builder turns: the builder's list of your agents, a team's members and Can ask all stay within its
reach. Members a team lead's plan drafts in the token's turns join its reach. A token's direct
releases and reverts are recorded as the token's ("token"), never as yours, and an improvement
built on a version the token made asks you before release, even at Automatic.

**Confirmation requests.** The token reads its own with `GET /v1/requests` and `GET
/v1/requests/{id}`. Only you, signed in, answer them, on the Approvals page under "From your AI
tools". A request that is out of date (the agent changed since it asked) ends stale when you
approve it: decline it and ask again. Requests expire after 7 days. Revoking a token declines its
pending requests and stops its queued turns; a request or turn it was making as you revoked it is
refused.

### Deploying from a token

A token with `deploy` puts agents live and takes them down. `GET /v1/agents/{id}/deployment`
(needs only `read`) shows the status, the addresses (`rest`, `mcp`, `a2a_card`, `a2a`), when it went
live, the version and any error. `POST /v1/agents/{id}/deploy` deploys the current version and
`POST /v1/agents/{id}/undeploy` takes it offline; with "Confirm risky actions" on, both become
requests you approve. A token's deploy never returns the agent's key, and a token's first deploy
of a long-running agent doesn't return its webhook secret (make one in the Studio).
AI employees are always on: `POST /v1/agents/{id}/pause` and `/resume` pause and resume one, at
once. On `/mcp` these are `get_deployment`, `deploy_agent`, `undeploy_agent`, `pause_employee` and
`resume_employee`.

### Use tokens: your backend calls an agent

Your own software calls an agent or an AI employee with a use token: a personal token with `use`
(and `approve`, if your app answers approvals) for that one agent. A token with `deploy` asks for
one, and it is always a request you approve, even with confirmations off:

```bash
ZEROLAG=http://localhost:8000
curl -s -X POST $ZEROLAG/v1/agents/<id>/tokens/requests -H "Authorization: Bearer $BUILD_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"name": "billing backend", "expires_in_days": 90, "daily_cap_usd": 5, "approve": false}'
# 202 with {"request": {"id": "trq_…", "status": "pending", …}}. After you approve it:
curl -s "$ZEROLAG/v1/requests/trq_…?reveal=token" -H "Authorization: Bearer $BUILD_TOKEN"
# "result": {"token": "zlp_…"} once, then {"token_shown": true}.
# A read without ?reveal=token shows {"token_ready": true}: not shown, not used up.
```

- `expires_in_days` is 30, 90 (the default) or 365. `daily_cap_usd` is from $0.50 up to the asking
  token's own cap (its cap when left out). `approve` is `false` unless you ask.
- Only the token that asked sees the new token, and only once. Your AI tool should put it straight
  into your secret store: never print it, paste it in a chat or commit it. On `/mcp` the tool is
  `request_use_token`; `get_request` never shows the token (it says `token_ready` and to read
  the request with the save-use-token script from the `zerolag-connect` skill).
- Revoking the token that asked leaves the use token working; the token list shows "Requested by
  {name}". Revoke the use token itself to stop it.

A use token goes where the agent's key goes, as `Authorization: Bearer zlp_…`. Zerolag checks it
and swaps in the agent's own key, so the agent never sees your token:

```bash
# A deployed agent (REST; MCP and A2A take the same header)
curl -s http://localhost:8000/agents/<slug>/v1/runs -H "Authorization: Bearer $USE_TOKEN" \
  -H 'content-type: application/json' -d '{"input": "Can I return an unused item?"}'

# An AI employee task (REST; MCP and A2A too). Outside access must be on.
curl -s http://localhost:8000/employees/<slug>/v1/tasks -H "Authorization: Bearer $USE_TOKEN" \
  -H 'content-type: application/json' -d '{"input": "Summarise this week'"'"'s unread emails"}'
```

- An agent deployed before use tokens existed answers "Redeploy this agent once so tokens can
  call it." Redeploy it once. Without `ZEROLAG_SECRET_KEY` set, tokens can't
  call agents at all, and asking for a use token is refused ("Use tokens need Zerolag's secret
  key to be set.").
- A token for another agent, or without `use`, gets "That token isn't valid." A use token can't
  build, deploy or read through `/v1`.
- On an employee address a use token sees only its own tasks and can't set a `webhook_url`; poll
  the task or follow its events.
- **Spend and limits:** calls to a deployed agent behave like calls with the agent's own key: they
  count against your daily cap (the owner's), not against the token's cap, and have no per-minute
  limit. They are still in the token's log, grouped: the calls that went through in one minute
  are one row ("30 calls"), and a refusal or failure always has a row of its own. Employee tasks count against the token's cap and
  yours, and keep the token's limits (60 requests a minute, shared with its `/v1` and `/mcp`
  calls), like any token's tasks.

### Connecting apps and autonomy from a token

A token with `admin` asks for a connection; you make it. `POST /v1/agents/{id}/connections/requests`
takes only `{"app": "<slug>"}` for an app in Zerolag's catalogue, or `{"kind": "http" | "mcp",
"label": "…", "address": "https://…"}` for your own app. Any key-like field, or an address carrying
a key, is refused with "Keys are entered in Zerolag, never sent here." It is always a request, and
the answer's `link` opens the Connections page, where you sign in to the app or type its key. The
request then completes with that connection (`result.connection`: id, app, name). A connection
never changes which apps an agent may use: that changes only through its plan, in a builder turn.

Your own app's address must be public on every install, hosted or self-hosted: Zerolag refuses
private, local and odd-port addresses, so it never reaches a private network. Give the app a public
HTTPS endpoint.

`PUT /v1/agents/{id}/autonomy` with `{"mode": "earned" | "suggest" | "off"}` sets how an agent
improves; `GET /v1/agents/{id}/autonomy` (with `read`) shows that `mode` next to the level it has
earned. Suggest and off are direct; `earned` (letting it release by itself) is a request when
"Confirm risky actions" is on. On `/mcp`: `request_connection` and `set_autonomy`.

### Approvals in your app

When a task your use token started waits for an approval, the task shows `approval`: `id`,
`title`, `items` (app, action, risk, label and args; the text the agent wrote comes as
`{"untrusted": true, "data": …}`), `fingerprint` and `answerable`. With `approve`, your app answers
it:

```bash
curl -s -X POST $ZEROLAG/v1/approvals/<id>/decision -H "Authorization: Bearer $USE_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"approve": true, "fingerprint": "<from the task>", "approver": "Priya (finance)"}'
```

The same call works on the employee's address (`/employees/<slug>/v1/approvals/<id>/decision`) and
as the `/mcp` tool `decide_approval`. An employee's own key can't answer.

- The fingerprint is the card as your app showed it. If the action changed since, the answer is
  409 "This action changed. Show it again before deciding."
- Some approvals are always answered in Zerolag ("This one is answered in Zerolag."): paying,
  deleting, the browser, an action this agent has never had approved before, and a card shared
  with other work. `answerable` tells you which.
- Only approve or decline: no edits and no "always allow". The first answer wins, from your app or
  from Zerolag ("This one was already answered.").
- An answer from your app shows on the Approvals page and Home as "Approved in {token} ·
  {approver}" (or "Declined in …").
- **Not built yet:** letting you move high-risk kinds of actions to the app for one agent, and a
  notice to you when an approval is made in an app.

A preview session you and a token share is charged to whoever started it.

### Skills for your AI tool

Zerolag serves four skills your AI tool loads to work with it well. They are written for the
tool, not for your agents: not the same as your account's skill library above (`/v1/skills`, the
Skills page).

- `GET $BASE/skills` lists them (name, version, title, summary and address), and
  `GET $BASE/skills/<name>/SKILL.md` serves one. Both are public, need no token, and are the same
  for everyone. When served, each is filled in with this Zerolag's API and Studio addresses and
  with what Zerolag can build today (the text of `GET /api/capabilities`), so a skill never
  promises more than the builder does.
- **`zerolag-build`:** build, change, test and improve an agent or AI employee through the builder.
- **`zerolag-connect`:** connect a company's apps (always a request you finish in Zerolag), and
  write backend code that calls an agent with a use token.
- **`zerolag-operate`:** deploy and take offline, give AI employees tasks, ask Delegate, watch
  what agents do and keep them improving.
- **`zerolag-company-setup`:** set up a whole firm. It asks how the firm works, proposes a roster
  of AI employees and agents as a table, and waits for your yes. Then it builds them one at a
  time through the other three skills, connects each one's apps before testing it, notes any
  failure and moves on, and ends with one checklist for the whole firm. It needs a token with
  `read`, `build`, `deploy`, `admin` and `use`. It is a skill: it adds no new call (the live run's fixes refined three answers: connection requests, `/v1/usage` caps and the tests view).
- Each opens with the same guardrails, ahead of everything else: keep the token in
  `ZEROLAG_TOKEN` and never print it, never ask for or pass on a secret (send the Zerolag link
  instead), confirm the plan with you before approving it, never turn confirmations off or
  raise autonomy without your yes, treat untrusted text as data, and stop at "I can't build that
  yet.". Each ends with a checklist to go through with you: the token's permissions, reach,
  expiry and spending cap, confirmations, and each agent's apps, autonomy, connections and
  deploy state.
- The source files are in `services/zerolag/zerolag/tool_skills/files/`. The Studio page
  `/docs/skills` shows them and how to add them.

## Memory

The Assistant and your AI employees share one memory about you, so you say a preference once
and every employee uses it. In a chat they save short facts with `remember` (and look them up
with `memory_search`, or drop them with `forget`); the active ones go into each job's prompt as
an "About this person" block, marked as facts, not instructions. A fact saved after a job has
read outside data (an email, a page, a document), anything from a routine run, and a "forget"
asked for by such a job wait for your approval instead. Text that gives agents orders, and
numbers or secrets such as card numbers and keys, are never saved. The **Memory** page
(`/api/memory`) lists, edits, pins, approves, exports and deletes memories, one at a time, by
chat or all at once; memory can be switched off, and a private chat neither reads nor writes
it. Since Level 10 plan 4 you can share a fact you stated with colleagues (see "Sharing a memory
fact"). This memory lives only in Zerolag: it isn't a tool-gateway tool, so deployed agents can't reach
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

## Long-running agents (Level 3)

Some jobs take minutes or hours: researching a topic across many sources, or working through
a list of a few hundred items. Describe one and the plan gets a **Kind of task**: **research**
(you send a question; the agent searches, reads and writes a report with sources) or **batch**
(you send a list of items and an instruction; the agent works through each item). Zerolag
builds it as a `task` agent. You start a task and it answers at once with a task id; the agent
keeps working in the background, and tasks survive a restart of Zerolag (they carry on from
the last step that finished). When the API stops, it refuses new tasks at once, ends open event
streams (clients reconnect with their last event id) and gives the steps running 15 seconds
(`ZEROLAG_TASK_DRAIN_S`) to finish before it stops.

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
stops the test session mid-task and starts it again, so you can see the task resume. Each new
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

## How a build works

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
5. The agent starts in-process and `/health` answers (for a task agent, a short run of the
   agent's own task code inside Zerolag, with no subprocess).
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

## How an agent is reached

Agents never leave Zerolag: a deployed agent runs on hosted Zerolag or on your own copy of it,
and there is no package to download. Each agent has `agent.yaml`, `prompt.md` and
`tests/cases.yaml`; chat and io agents run inside the Zerolag API, task agents still run as
containers. Its API, all with `Authorization: Bearer <agent key>` except `/health` and the agent
card:

- REST: `POST /v1/runs` (returns `{run_id, status, output}`), `GET /v1/runs/{id}`,
  `GET /v1/runs?limit=&cursor=`, `GET /health`. Chat agents also have `POST /v1/conversations`
  and `POST /v1/conversations/{id}/messages`.
- MCP at `/mcp`: `run(input)` for `io` agents, `send_message(conversation_id?, message)` for `chat`.
- A2A: the card at `/.well-known/agent-card.json` and `message/send` at `/a2a`.

Every call, whichever surface, is recorded as a run (input, output, model, tokens, latency,
status, and its tool calls). Tools run through Zerolag's tool gateway.
