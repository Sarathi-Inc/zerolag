# Zerolag Level 3 — Long-running agents (design)

Date: 2026-11-29
Status: draft for the user's approval
Builds on: Levels 1–2 (complete, on `main`): `2026-11-28-zerolag-level2-design.md`,
`2026-11-29-zerolag-l2-hardening-design.md` ("Parked for later levels"); capability levels in
`docs/agent-builder-capability-levels.md` (Level 3 = "Long-running agent").

## 1. Intent

Today every run is one HTTP request: at most 10 tool calls and 120 seconds, saved only when it
ends. If the container restarts mid-run, the run is gone. Level 3 lets an AI employee **work on
one task for minutes or hours**, such as deep research or a batch of hundreds of items. It
**keeps going after a crash, restart or redeploy**, **shows progress**, **can be stopped**, and
**hands back the result later**, either when polled or through a webhook.

Why now, and the bar (user, 2026-11-29): Zerolag is open source, so Level 3 has to be "above
average quality and complexity". It should be a version that holds up for strangers and can be
deepened later without redoing it. The user asked for OpenCompany and the wider open-source
field to be studied first, Temporal included. Those findings are in §5.

**Architecture (user, 2026-11-29: "yes"):** a built agent stays a standalone program. Its
durability lives **inside the agent package**, not in a central Zerolag engine. A downloaded
agent must still run long tasks with `docker compose up` and nothing else. This is the main
difference from OpenCompany, where agents live inside one app on one Temporal server.

## 2. What it unlocks

- **Deep research:** "research these 10 companies and write a comparison report, with
  sources". This is one task, taking 10–60 minutes and making 50–300 tool calls.
- **Batches:** "for each of these 200 URLs, summarise the page and tag its topic", or "check
  each of these 80 product pages for a price". Each item is done and saved on its own.
- **Fire-and-forget from other systems:** a caller starts a task and gets a webhook when it
  is done, through REST, an MCP tool, or the A2A task API with streaming and push
  notifications.

## 3. Goals, non-goals, anti-goals

**Goals**
- **Durable tasks.** Each step is saved as it finishes. After a crash, restart or redeploy, a
  task resumes from the first unfinished step and doesn't redo finished ones.
- **An async API on every surface:** start, status, live progress (SSE), cancel, list.
  Signed webhooks follow the Standard Webhooks spec.
- **Limits on every task** (time, tool calls, dollars). When one is reached, the task stops
  cleanly with a partial result, and stays inside Zerolag's daily cap and the agents' share.
- **Retries that are safe.** Transient model errors are retried. Tool steps are safe to
  repeat because every Level 2 tool only reads. The guard for actions that must not repeat
  ships now, unused until Level 5.
- **Long context that works.** A two-hour research task never overflows the model's
  context. It works from a plan and notes, not the full transcript.
- **The builder plans long tasks.** It spots when a request needs a long task, plans one,
  and its build tests kill a task part way through and check that it resumes.
- **Studio shows tasks:** live progress, a Stop button, history, cost.
- **Template versions with rebuild:** an agent built on an older template can be rebuilt on
  the latest one in one action, so fixes reach old agents.

**Non-goals (Level 3)**
- Schedules and triggers ("every morning…"): Level 5.
- Waiting for a human to approve a step: Level 5. The step journal is designed so a
  paused-for-approval state can be added.
- Tools that change things in the world (send, buy, post): Level 5.
- The user's own documents: Level 4.
- Several copies of one agent sharing tasks across machines. One container per agent;
  Postgres keeps the door open.
- Parallel sub-agents and agent teams: Level 8.
- Tasks that run for days. The maximum is 4 hours.

**Anti-goals (a failure even if it works)**
- A downloaded agent that needs Zerolag, Temporal or any extra service to run long tasks.
- A task that silently loses work, silently redoes finished work, or silently stops. Every
  end has a status and a plain sentence.
- A task that can spend without bound. Every task has a dollar limit, and the owner's daily
  cap still applies.
- Hiding the model's context problem behind "just send everything". OpenCompany does this
  and has to truncate transcripts to the opening prompt.

## 4. Constraints

- Open-source, self-hostable dependencies only. Check every licence.
  - DBOS Transact (`dbos` 3.7.0): **MIT** (checked from the installed package, 2026-11-29).
  - Its runtime dependencies: SQLAlchemy (MIT), psycopg (LGPL-3.0, OSI), PyYAML, croniter,
    click, python-dateutil, typing-extensions.
  - The `dbos-enterprise` extra and the hosted Conductor/console are **not** used.
- Models only through Zerolag's gateway (metered) when deployed by Zerolag, or through the
  owner's own `MODEL_API_KEY` in standalone mode, as today.
- Tool results are untrusted data, never instructions, including in notes the model writes.
- One container per agent. SQLite by default, Postgres when `DATABASE_URL` is set. Deployed
  agents already keep their database on a volume that survives redeploys
  (`services/zerolag/zerolag/runtime/activity.py`).
- Plain-sentence errors, never leaking keys, URLs or headers.
- Existing `chat@1` and `io@1` agents keep working unchanged.

## 5. Approaches considered

Research on 2026-11-29: OpenCompany's code, a survey of durable-execution projects, and a
DBOS spike.

**OpenCompany (Temporal).**
- **How it works:** each agent is a Temporal workflow, and every model call and tool call is
  an activity. It ships Temporal's *development* server on SQLite inside its container. Temporal
  says that server is not for production, and a Temporal minor upgrade wipes it.
- **Worth copying:**
  - all retry rules in one file, with a list of errors that are never retried;
  - a guard for actions whose outcome is unknown: attempt > 1 means "may or may not have
    happened", so don't redo it;
  - layered context handling: clear old tool results, then summarise at 80% of the context
    window, then clip;
  - a spend check before each model call;
  - tests that replay the previous release's recorded runs and kill a worker mid-tool.
- **Not worth copying:**
  - the whole transcript is passed into every step, which needs 1 MB/1.9 MB guards and a
    silent truncation;
  - a 4,053-line agent workflow with 33 version patches;
  - no per-run time limit;
  - six Temporal-specific bugs in its history (controller death without continue-as-new,
    oversized payloads, a restarted worker that never polled).

**Options surveyed** (licence checked from LICENSE files):

| Option | Licence | Extra services | Fit |
|---|---|---|---|
| Temporal | MIT | A server plus a production DB (Postgres, MySQL or Cassandra) | Platform-scale. Breaks standalone agents. |
| **DBOS Transact** | MIT | **None.** A library, with SQLite or Postgres | **Fits** |
| Absurd | Apache-2.0 | A Postgres container | Young. No SQLite. |
| Hatchet | MIT | Postgres plus an engine | 2 containers per agent |
| LangGraph checkpointer | MIT | None | Only with LangGraph's graph model |
| Restate / Inngest | BSL 1.1 / SSPL | — | Fail the licence rule |

**Approaches**
- **A. Our own step journal on SQLAlchemy.** No dependency and full control, but we
  re-invent leases, recovery, cancel races and fork-from-step.
- **B. DBOS inside each agent package, behind our own thin facade (chosen; user, 2026-11-29:
  "lets move forward with dbos as recommended").** Recovery, cancel, durable sleep, queues
  and fork-from-step come from a tested library, with no extra service. The facade
  (`app/durable.py`) is the only module that imports `dbos`, so A remains a fallback if the
  terms change.
- **C. A central Temporal in Zerolag.** Rejected. It moves durability out of the agent,
  breaks standalone agents, and is a heavy service to run.

**Spike results (DBOS 3.7.0, async workflows, SQLite system DB, `kill -9`):**
- **Kill at step 3, then restart on the same version:** steps 0–2 are not redone. The step
  that was running (3) runs again, then the task finishes. Steps are at-least-once; finished
  steps are exactly-once.
- **Restart on a new `application_version` (a redeploy):** DBOS leaves the old workflow
  `PENDING` forever.
  - **Fix that works:** cancel the old workflow, then `fork_workflow(id, start_step,
    application_version=new)`. Finished steps are kept, and the task completes on the new
    version.
  - A fork has a new workflow ID, so our task ID must be our own, stable ID.
- **Cancel mid-task:** it stops after the current step and runs nothing more. Awaiting a
  cancelled workflow raises `DBOSAwaitedWorkflowCancelledError`, which must be handled.
- **Step numbering:** step numbering counts `set_event` calls as steps. `start_step` must
  come from DBOS's own recorded steps, never from our own count.

## 6. Decisions

### 6.1 A new template: `task@1`

Long tasks get their own template, `templates/task/`, next to `chat@1` and `io@1`. Those two
stay as they are. Code shared with them (model client, tool adapter, auth, settings) goes in
`templates/_shared/`, kept identical by the existing drift tests.

`task@1` has two shapes, chosen in the plan:
- **`research`:** the input is a job in plain words ("compare these 10 companies on…"). The
  output is a report, Markdown with a Sources section, or JSON if the plan sets an output
  schema.
- **`batch`:** the input is a list of items (strings or JSON objects, 1–1000 items), plus an
  optional instruction. The agent does the same job on each item. The output is one result
  per item (ok/failed with a sentence), plus an optional final summary if the plan asks for
  one.

### 6.2 Durable engine: DBOS behind `app/durable.py`

- `dbos` is pinned to an exact version in the package's `pyproject.toml`. An upgrade is a
  template change with the full test suite.
- **DBOS's system tables:**
  - SQLite mode: a separate SQLite file next to the app database in the same data
    directory/volume (`data/dbos.sqlite`).
  - Postgres mode: the same database, with DBOS's default schema.
- **Workflows and steps:**
  - A **task** is one top-level workflow.
  - In `research`, each model turn is one step, and each tool call is one step.
  - In `batch`, each item is a child workflow on a DBOS queue (concurrency 4 by default,
    from the plan, at most 8), and each item's model turns and tool calls are steps.
  - Finalising (the report or summary) is a step.
- **Context by reference, not by copy.** Step outputs saved by DBOS are small: IDs, counts,
  short status. Transcripts, tool results, notes and item results live in our own tables (§6.4),
  so DBOS's journal never carries large payloads.
- **Determinism:** the workflow body only calls steps and facade functions. Clock reads,
  random IDs and I/O happen only inside steps. This is template code we test, not
  generated code: the builder writes only `prompt.md`, plan fields and test cases.
- **`application_version`** = `<template>@<version>+<build_id>` (for example
  `task@1+bld_4c20…`).

### 6.3 Restarts and redeploys

At startup, before serving, `durable.recover()` runs:
1. **Workflows from this `application_version`:** DBOS recovers them itself.
2. **Pending workflows from an older version of the same template major** (`task@1+…`):
   cancel the old workflow, fork it onto the current version from its first unfinished
   recorded step, and store the new workflow ID on the task.
3. **Pending workflows from a different template major, or a different shape** (research vs
   batch): the task ends `interrupted` with "This task was stopped by an update to the agent.
   Start it again."

**A task finishes the job it was given (my call).**
- At start, the task stores a snapshot of its plan: prompt text, shape, tools, limits and
  output schema.
- A resumed or forked task runs the **new template code** with **its own snapshot**.
- Exception: tools are narrowed to those the new build still allows, because the gateway
  token follows the deployed build.
- So a redeploy never changes a running task's instructions or limits halfway through.

**Template versions become `major.minor` (my call).**
- `template.yaml` `version: 1` becomes `version: "1.0"`. Stamps read `task@1.0`, and the
  existing `chat@1`/`io@1` count as `1.0`.
- A **minor** bump is a fix that can still resume older journals; the replay corpus enforces
  this. A **major** bump is anything that can't.
- "Rebuild on the latest template" is offered for minor bumps. A major bump shows the same
  action with the warning "Tasks still running will be stopped."
- A rebuild re-renders the current plan and its slots (`prompt.md`, test cases) onto the new
  template **without calling the builder model**. It then runs the normal checks and test
  cases, which do cost a little model spend.

**Graceful stop:**
- On SIGTERM: stop accepting new tasks (503 with a plain sentence), let running steps finish
  for up to 20 s, then exit. Anything unfinished resumes on the next start.
- Zerolag's Docker target stops agent containers with a timeout of at least 30 s.

**Step compatibility rule:** within a template major, the order and kind of steps in a
workflow may only change in ways older journals can still replay. The replay corpus in §6.12
enforces this.

### 6.4 Data model (in the agent's own database)

- **`tasks`** holds:
  - `id` (`task_…`, ours, stable), `shape`, `status`, `input`, `instruction`;
  - `limits` (JSON), `usage` (tokens, cost, tool calls, elapsed);
  - `result` (JSON or text), `error` (sentence);
  - `workflow_id` (the current DBOS ID), `app_version`, `webhook_url`, `idempotency_key`;
  - `created_at`, `started_at`, `finished_at`.

  Statuses: `queued`, `running`, `succeeded`, `failed`, `cancelled`, `stopped` (a limit was
  reached, with a partial result), `interrupted`.
- **`task_events`** (`task_id`, `seq`, `type`, `data`, `at`) is the progress feed. It's
  written inside steps, so it is durable and replays cleanly. Types: `status`, `plan`,
  `note`, `tool_call`, `item_done`, `limit`, `cost`.
- **`task_items`** (batch: `task_id`, `index`, `input`, `status`, `result`, `error`, `usage`).
- **`task_turns`** holds each model turn's messages and tool results, referenced by step
  outputs. It is used to rebuild context and for Activity.
- **`task_notes`** holds the research plan (to-do items with a status) and notes the model
  writes.
- **`webhook_deliveries`** (`task_id`, `event`, `webhook_id`, `attempt`, `status_code`,
  `at`, `next_at`).
- Existing `runs` and `conversations` tables are unchanged.

### 6.5 Long context: plan and notes (research)

- **Two internal tools.** The model gets two internal tools besides its Level 2 tools:
  - `update_plan(items[{text, status}])`
  - `write_note(text, sources[])`

  These are not gateway tools, and they aren't metered. Notes are capped at 2,000
  characters each and 200 per task. They are stored as data and shown back to the model
  inside the untrusted-data wrapper, like tool results.
- **What the model sees each turn.** `build_context` is a pure, versioned function. Each
  turn the model sees:
  - the system prompt;
  - the task;
  - the current plan;
  - all notes, or, past a size budget, the most recent notes in full plus one-line titles
    of older ones;
  - the last 6 tool exchanges in full;
  - one line per older tool call (name, input, ok/failed).

  The total is kept under a budget well inside the model's context window. Older tool
  results are never resent.
- **Finishing.** The model finishes by calling `finish(report)`, or the task reaches a
  limit. On a limit, one final step asks for the best report from the plan and notes (as
  Level 2 does at its deadline).

### 6.6 The async API (on top of what the template serves today)

**REST, behind the same `AGENT_API_KEY`:**
- `POST /v1/tasks`
  - Body: `{input | items, instruction?, limits?, webhook_url?}`. Header: `Idempotency-Key`.
  - Answers `202` with the task.
  - A repeated `Idempotency-Key` with the same body returns the existing task. With a
    different body it gets `409`.
  - Per-request `limits` may only lower the plan's limits.
- `GET /v1/tasks/{id}`: status, progress summary, usage, and the result when done.
- `GET /v1/tasks/{id}/events`: SSE from `task_events`. It honours `Last-Event-ID`, and ends
  when the task ends.
- `POST /v1/tasks/{id}/cancel`: idempotent. The task stops at the next step boundary.
- `GET /v1/tasks?status=&cursor=`: list.
- `GET /v1/tasks/{id}/items?cursor=`: batch item results.
- `POST /v1/runs` on a `task@1` agent answers `400`: "This agent works on long tasks. Start
  one with POST /v1/tasks."

**MCP** gets the tools `start_task`, `get_task` and `cancel_task`. `get_task` returns
progress and, when done, the result.

**A2A:**
- `message/send` creates a Task in the `working` state and returns at once.
- `tasks/get` and `tasks/cancel` map to ours.
- `message/stream` streams status and artifact updates from `task_events`.
- Push-notification config maps to our webhook.
- The agent card declares `streaming: true` and `pushNotifications: true`.

**Concurrency:** at most 3 running tasks per agent by default, set in the plan, at most 10.
More are `queued`, in a DBOS queue. With more than 100 queued, the answer is `429`: "This
agent has too many tasks waiting. Try again later."

### 6.7 Limits

- **Set in the plan (`task.limits`), with defaults and ceilings:**

  | Limit | Default | Maximum |
  |---|---|---|
  | Time | 30 min | 4 h |
  | Tool calls | 150 | 1,000 |
  | Cost | $2.00 | $20.00 |
  | Batch items | — | 1,000 |
  | Item time | 5 min | — |

  The plan shows these in words: "Stops after 30 minutes, 150 searches/reads or $2.00,
  whichever comes first."
- **The time limit counts running time (my call):** time spent `queued`, or with the container
  down, doesn't count. Separately, a task that hasn't finished **24 hours after it was
  created** ends `interrupted` with "This task couldn't finish within a day. Start it again."
  This keeps "no multi-day tasks" true even when an agent is down for a long time.
- **Checked before every model turn and tool call.** When one is reached: one final step
  builds the partial result, then status `stopped`, with the sentence for that limit, for
  example "Stopped after 30 minutes. Here is what it found so far."
- **Daily cap and agents' share (user, 2026-11-29: raise the default).**
  - `default_daily_cap_usd` goes from $5 to **$20**. It is still set by
    `ZEROLAG_DAILY_CAP_USD`, and the agents' share stays 60%, so $12 a day.
  - When a task starts, Zerolag checks its dollar limit against what is left of the agents'
    share today. If the limit can't fit, the task still starts, with the warning "Today's
    remaining agent budget is $X, so this task may stop early."
  - If the gateway refuses a call because of the daily cap or
  the agents' share, the task ends `stopped` with the gateway's sentence and keeps its
  partial result. It does not retry until tomorrow.
- **Where a step's cost comes from:**
  - My call: the gateway adds an `x-zerolag-cost-usd` response header to every metered
    model call, and the tool gateway already returns `cost_usd`.
  - In standalone mode the package carries the model's prices in `agent.yaml`, written at
    build time from `config/models.yaml`, and computes the cost from token usage.

**How a batch ends (my call):**
- **`succeeded`:** every item was attempted. Some may have failed; each failed item carries
  its own sentence, and the result lists them.
- **`failed`:** every item failed, or the task itself hit an error.
- **On a limit or cancel:**
  - items not started yet become `skipped`;
  - items already running finish their current step, then stop as `skipped`;
  - the task ends `stopped` or `cancelled`, with the items done so far.
- **The dollar limit and the tool-call limit apply to the whole task.** Each item also has
  its own time limit (5 minutes).

### 6.8 Retries and repeated actions

- **One retry-policy file in the template (`app/retry.py`):**
  - Model calls: up to 5 attempts, exponential backoff with jitter (2 s → 60 s), for 429,
    5xx, timeouts and connection errors. Never for 4xx refusals: invalid request, daily cap,
    model not allowed.
  - Tool calls follow Level 2 behaviour: a failed tool returns an error to the model, and
    the engine does not retry it.
- **At-least-once steps.** A step cut off by a crash runs again (spike-confirmed). Accepted
  and documented:
  - A model turn may be billed twice once in a while.
  - Read-only tools repeat harmlessly.
- **The unknown-outcome guard ships now.** The tool registry gets a `repeatable` flag, and
  every Level 2 tool is `repeatable: true`. For a non-repeatable tool, a step on its second
  attempt returns "This action may or may not have happened. Check before trying again"
  instead of running. Nothing uses this until Level 5, but the template contract has it from
  `task@1`.

### 6.9 Webhooks

- **Standard Webhooks spec:**
  - headers `webhook-id`, `webhook-timestamp`, `webhook-signature`;
  - HMAC-SHA256 over `id.timestamp.body`, as `v1,<base64>`;
  - secret `whsec_…`.
- **Secret:** one per deployed agent (`WEBHOOK_SECRET`), generated by Zerolag at deploy.
  Studio shows it once, like the agent key, and it can be rotated. In standalone mode it's
  in `.env`.
- **Events:** `task.succeeded`, `task.failed`, `task.cancelled`, `task.stopped`,
  `task.interrupted`. The body is `{type, task: {id, status, usage, error}, result_url}`. The
  result itself is fetched with the API key, not pushed.
- **Delivery:** a DBOS workflow per delivery (durable retries using `DBOS.sleep`) with
  backoff 30 s, 2 m, 10 m, 1 h, 6 h, 24 h. The delivery is done at the first 2xx, and given up
  after the last attempt. Each attempt is recorded in `webhook_deliveries`.
- **Destination safety:** only public `https` URLs, resolved and pinned with the same
  public-address guard as `read_page`/`fetch_json`
  (`templates/_shared/tools/web_safe.py`). Redirects are not followed, timeout is 10 s, and the
  response body is ignored.

### 6.10 Builder (Zerolag)

- **Capabilities.** The list moves to Level 3: "long research and batch tasks, up to 4
  hours, with progress, stop and webhooks". It still declines schedules, approvals, sending
  or changing things, the person's own documents, and agent teams.
- **Plan (PRD).** `template` gains `"task"`, with a `task` section: `{shape, limits,
  concurrency, output}`. The plan panel shows it in plain words: shape, limits, "Tells you
  when it's done (webhook)".
- **When to choose `task`:** requests that are clearly long or many. Examples: "deep
  research", "a report on 50 companies", "for each of these 300…", "go through this whole
  list", or anything that can't finish in about 2 minutes or 10 tool calls. Short questions
  stay `chat`/`io`. Eval cases cover both sides and the declines (§6.12).
- **Build tests for `task` agents use small inputs** (3–5 items, or a narrow research job
  with tight limits), so a build stays under about $1 of model spend. New check kinds:
  - `task_succeeds` (with the existing content checks on the result);
  - `resumes_after_kill`: the build runner kills the preview container after event N,
    restarts it, then asserts the task finishes, that no finished step ran twice (counted
    from tool events per step key), and that its status is `succeeded`;
  - `stops_at_limit`;
  - `cancel_stops`.
- **Where `task` build tests run (my call):**
  - In a **real preview container**, never imported into Zerolag's own process. DBOS is one
    per process, and a real `kill -9` needs a real process.
  - **With no Docker** (`ZEROLAG_RUNTIME=inprocess`), the build starts the package as a local
    subprocess on a free port, with its own data directory, and kills that instead. It is
    the same test.
  - Task builds get a 30-minute build timeout, a 10-minute timeout per case, and builder and
    preview tokens that live at least that long. Quick builds keep 15 minutes and 150 s.

### 6.11 Zerolag platform

- **Public proxy.** `/agents/<slug>/v1/tasks…` is passed through, including SSE: a streamed,
  long-lived response with keep-alive comments every 15 s and no buffering. Creating a task
  counts against the agent's per-minute limit. Status reads and event streams have their
  own, looser limit.
- **Gateway limits for tasks (my call): the server keeps enforcing them.**
  - Deploy writes the plan's `max_tool_calls` onto the agent's token, next to its tool list.
  - The tool gateway's per-run cap (`RUN_LIMIT = 10` in `tools/routes.py`) becomes "the
    token's limit, or 10 when it has none". So a task's ceiling (≤ 1,000) is checked
    server-side too.
  - `task` agents get higher per-minute limits: 300 model calls and 600 tool calls a minute.
    Quick agents keep 60 and 120.
  - A 429 from the gateway is a transient error for the agent's retry policy (§6.8).
- **Metering.** The task ID is sent as the run ID header on every model and tool call, so
  usage and tool events group per task, as Level 2 runs do today.
- **Previews.** Test-tab previews of `task` agents get a volume per project, so tasks
  survive the kill test and preview restarts. A preview task's time limit is capped at
  15 minutes.
- **Deploy.** Deploy generates `WEBHOOK_SECRET`, and the container is stopped with a timeout
  of at least 30 s.
- **Activity.** Activity reads tasks from the agent (`GET /v1/tasks`) the way it reads runs
  today.
- **Template versions and rebuild.**
  - Every build already records its template stamp.
  - When a newer version of the agent's template exists, the Versions tab shows "Rebuild on
    the latest template". It runs a normal build from the current plan and keeps the same
    deploy flow.
  - This applies to `chat`/`io` too, the first time any of them gets a version 2.

### 6.12 Studio

- **Test tab (`task` agents):**
  - a start form (job text, or items pasted one per line or as JSON);
  - a live progress panel: plan with checkmarks, latest notes, items done "137 of 200", tool
    steps, cost and time against limits;
  - a **Stop** button;
  - the result (report, or an item table with failed items);
  - a "Simulate a restart" button, preview only, so the person can watch it resume.
- **Activity:** tasks with status, duration, cost, tool calls. A task's detail shows a
  timeline from `task_events` and its items.
- **Deploy tab:**
  - tasks API examples (start, poll, stream, cancel);
  - the webhook secret (shown once, rotate);
  - how to verify a signature, with a 10-line Python snippet;
  - MCP and A2A notes.

### 6.13 Testing (what proves it works)

- **Template tests (fast):**
  - the facade;
  - context building (pure function, golden cases);
  - limits;
  - idempotency keys;
  - webhook signing against the Standard Webhooks reference vectors;
  - SSE resume with `Last-Event-ID`;
  - the unknown-outcome guard.
- **Template durability tests (real processes, SQLite and Postgres):**
  - `kill -9` at several points (mid model step, mid tool step, between items, during
    finalising), then restart and assert that no finished step repeated and the result is
    right;
  - a redeploy fork (new version);
  - a different-major restart, which must end `interrupted`;
  - a cancel race (cancel during a step);
  - a webhook receiver that is down, then comes back.
  - The model is a deterministic fake, as in today's template tests.
- **Replay corpus (release gate).** Recorded journals of `task@1` tasks are checked in as
  fixtures. Every later `task@1.x` template must resume them (OpenCompany's N-1 replay idea).
- **Service tests:**
  - proxy SSE pass-through and timeouts;
  - task metering by run ID;
  - Activity;
  - deploy secret generation;
  - preview volumes;
  - the `resumes_after_kill` runner.
- **Live test (opt-in, real money, under $2):** build a research `task` agent and a batch
  agent, kill each mid-task, check that it resumes, and that Activity and Usage show it.
- **Builder evals:** about 8 new cases: long research, batch, borderline "quick question
  stays chat", plus declines (a schedule, an approval, "email each result").

## 7. Steps (one plan each; the user tests after each)

| Plan | Delivers |
|---|---|
| **1. `task@1` template** | DBOS facade, data model, research and batch shapes, context building, limits, retries, async REST/MCP/A2A, webhooks, graceful stop, recover/fork, standalone package and README, all template and durability tests, replay corpus seed |
| **2. Zerolag for tasks** | PRD `task` section, capabilities, builder prompt and eval cases, `task` build checks including `resumes_after_kill`, proxy routes with SSE, metering by task, previews with volumes, deploy secret and stop timeout, gateway cost header, Activity API, live test |
| **3. Studio** | Test tab progress/stop/result, Activity tasks, Deploy docs and webhook secret, plan panel task section, "Rebuild on the latest template", docs |

## 8. Left to the builder

- Exact table columns, indexes and migrations (the template's add-missing-columns approach,
  or Alembic-lite).
- The context budget numbers and the exact `build_context` rules, inside §6.5.
- SSE event payload shapes, inside the event types in §6.4.
- How the first unfinished recorded step is found for a fork. Use DBOS's recorded step list;
  the spike found `set_event` calls are numbered as steps.
- How the build runner picks "event N" for the kill test, and how it restarts the preview.
- Studio layout details within §6.12, following the existing design system.

## 9. Risks and how they are handled

- **DBOS open-core drift** (some features are Enterprise-only today, and the console is
  hosted). We use only the MIT core, pinned. The facade keeps a home-grown journal possible.
- **Redeploys leaving tasks stuck.** Handled by `recover()` with fork, spike-proven. It is
  tested on every template release.
- **SQLite allows one writer.** Fine for one container per agent: DBOS and our tables share
  the volume, and writes are small. Postgres is supported for heavier use.
- **A model turn billed twice after a crash.** Accepted and documented. The cost limit still
  holds.
- **Long-context quality.** `build_context` is versioned and covered by golden tests. The
  live test checks a real 20–40 tool-call research task.
- **Build cost and time for task agents.** Kept to small inputs and tight limits. A build
  over about $1 is a bug.
