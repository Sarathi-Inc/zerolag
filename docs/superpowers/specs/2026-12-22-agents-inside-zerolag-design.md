# Agents inside Zerolag (drop the download) — design

Status: draft, 2026-12-22. Owner decisions (2026-12-22): agents never leave Zerolag; no package
download; agents run inside Zerolag (approach B); existing agents' SQLite data is migrated and
the SQLite files, containers, volumes and images are removed; agents require
`ZEROLAG_SECRET_KEY`; runtime changes are recorded and tested ("record and test", below).

This is the "drop the download" design that the Level 10 design left for later
(`docs/superpowers/specs/2026-12-18-level10-organisations-design.md`, Non-goals, and the
chat/io note under Sharing; `docs/agent-builder-capability-levels.md`, Level 10: "No more
downloaded agent packages… end-user memory moves from the container into Zerolag's database").

## Why

A deployed agent already depends on Zerolag: its model calls go through the gateway, its tools
through the tool gateway, its knowledge and skills through Zerolag, and its owner reads its runs,
feedback and memory through Zerolag. The download and the per-agent container keep a promise
("runs on its own, without Zerolag") the product no longer makes, and they cost a lot:

- ~10,000 lines of template app code (`templates/{chat,io,task}/skeleton`) plus vendored copies
  of Zerolag's tools kept identical by drift tests.
- A Docker image built per deploy (~4 minutes), a container per agent and per test session, the
  Docker socket mounted into the API, a separate `zerolag_agents` network.
- Agent data in a SQLite file per agent, which Zerolag reads back over HTTP with a key it reads
  out of the container's environment; the feedback inbox and the self-evolving loop poll it.
- Level 10 needs each person's memory and cost on a deployed agent; that can't happen while the
  memory lives in the agent's container.

Success: deploying an agent takes seconds; every agent's runs, conversations, memory, feedback and
tasks are rows in Zerolag's Postgres; Zerolag ships and runs with no Docker access; every existing
integration keeps working unchanged (same addresses, same keys, same request and response shapes).

## Goals

1. **One agent runtime in Zerolag** that runs any chat, io or task agent from its current version
   (prompt, plan, tools, skills, memory settings, output schema, task settings).
2. **The same public surface** at `/agents/<slug>/…`: REST `/v1/…`, MCP at `/mcp`, A2A card and
   JSON-RPC, task events (SSE), feedback, per-user memory, delete-a-user. Existing `zla_` agent
   keys and `zlp_` use tokens keep working.
3. **Agent data in Zerolag's Postgres**, owned by the agent's project, with Alembic migrations.
4. **Task agents on Zerolag's own DBOS** (the one Delegate and AI employees already use), keeping
   today's durability: resume after a restart, approvals and browser waits that don't count
   against limits, unknown outcome instead of a second call for non-repeatable tools, webhooks
   with retries.
5. **Deploy = point the agent at a ready version.** No image, no container, no health wait.
6. **No reader of agent data talks to a container**: activity (Runs page, `/v1` and `/mcp`
   activity calls), feedback inbox, self-evolving collect and watch, hand-offs, evals, Try/Test.
   *(Plan 1 call, 2026-12-22)*: in plans 1–2 they keep calling the agent's own API, now served
   in-process by the native runtime, so their checks (sanitising, secret-echo guard, 2b's access
   rules) stay untouched, and the feedback sync keeps its schedule but reads in-process. Reading
   the tables directly, and dropping the sync, is a clean-up for plan 3.
7. **Migrate every existing deployed agent's data**, then remove the containers, volumes, images,
   the Docker socket and network, and every download and standalone path.

## Non-goals

- Connections (apps, custom HTTP/MCP) for deployed agents. Separate design; this one makes it
  easier but doesn't do it.
- Per-person memory and cost for colleagues using a shared deployed agent (Level 10 follow-up).
  This design stores memory per end user exactly as today, keyed by `X-User-Id`.
- Encryption at rest for agent data (Level 10's encryption design covers it).
- A separate agent-runner service (approach C). The runtime is written so it could move into its
  own process later; it runs in the API process now.
- Changing what the builder writes (still only `prompt.md` and `tests/cases.yaml`) or adding new
  agent kinds or tools.
- Changing the public API's shapes. Any change a caller could notice is a bug in this work.

## Anti-goals (a failure even if it works)

- An existing integration breaks: a caller's key, URL, request or response changes.
- An existing agent loses data it had: runs, conversations, per-user memory, feedback, finished
  tasks.
- One busy agent makes the Studio or the API slow for everyone.
- A rule weakens: models only through the gateway and metered; tool results untrusted; secrets
  never in errors; a request's writes committed before its response.

## Approaches considered

- **A. Load each agent's template app into the API process** (extend `runtime/inprocess.py`),
  data in a Postgres schema per agent. Least rewriting, but DBOS is one per process (task agents
  and Zerolag's own jobs would fight over it), every agent adds a copy of the code to memory, and
  Zerolag would still talk to its own agents over HTTP.
- **B. One native agent runtime in Zerolag (chosen by the owner).** The three templates become
  Zerolag modules; data in normal tables; task agents on Zerolag's DBOS. Most work, fewest moving
  parts left.
- **C. B as a separate runner service.** Isolation and separate scaling, one more service.
  Deferred: B's module boundary keeps this possible.

## Design

### Where the code goes

A new package `services/zerolag/zerolag/agents/` (name is the builder's call), split so it can
later run in its own process:

- `config.py` — reads an agent's version from the build's stored files (`prompt.md`, the plan
  snapshot from `agent.yaml`, `memory.json`, skills) into one immutable `AgentConfig`. Cached by
  build id.
- `models.py` — the tables (below).
- `chat.py`, `io.py`, `task/` — the three kinds, ported from the skeletons with their behaviour
  and limits unchanged (tool loop limits, run deadline, final-turn rule, 40 earlier turns, JSON
  output check with the existing schema vetting, memory tools and checks, skills tools).
- `api.py`, `mcp.py`, `a2a.py` — the public routes, mounted under `/agents/<slug>/` in place of
  the proxy's upstream call. The proxy keeps its checks (use-token swap, body caps, in-flight and
  stream caps, header defusing, timeouts) and calls the runtime in-process.
- `auth.py` — checks a `zla_` bearer against `AgentRuntime.agent_key_hash`; `/health` and the A2A
  card stay public; `X-User-Id` rules unchanged.

Model calls use the in-process gateway caller (`gateway_model_caller`, as the Assistant does);
tool calls use `call_tool_inprocess` with the agent's `agent` token, so metering, the agents'
share of the daily cap, per-run tool caps, limits and ToolEvents are unchanged. The agent's
token no longer has to exist in plaintext anywhere outside Zerolag.

### Data (Zerolag Postgres)

New tables, each with `project_id` (the agent) and an `env` column (`deployed` | `preview`):

- `native_runs` (today's `runs`, plus `project_id`, `build_id`, `env`); `native_conversations`.
- `native_memories` (per end user; today's `memories`) — the end user is `(project_id, user_id)`.
- Feedback: `native_feedback` (today's per-agent `feedback` table) keeps the public feedback API
  exact; the existing sync copies it into `FeedbackItem` in-process. Writing straight into
  `FeedbackItem` and dropping the sync is plan 3's clean-up (see goal 6).
- Task agents: `agent_tasks`, `agent_task_events`, `agent_task_items`, `agent_task_turns`,
  `agent_task_notes`, `agent_webhook_deliveries` (today's `taskstore.py` tables, plus
  `project_id`, `build_id`, `env`).

Retention and delete rules stay as today (memory sweep, `DELETE /v1/users/{uid}` deletes that
user's runs, conversations, memories and feedback). Deleting an agent deletes its rows.

### Task agents on Zerolag's DBOS

The research and batch workflows, webhook delivery and the item queue are registered with
Zerolag's DBOS at `launch()` (next to `run_job`), with the same small-checkpoint rule (bodies in
tables, ids in DBOS). Per-agent `concurrency` and `item_concurrency` become queue partitions keyed
by agent and by task. A task records the build it started on (`plan_snapshot`, `build_id`), so a
redeploy never changes a running task. Recovery on API start keeps today's rules (24 h expiry,
resume, error → failed); "fork an older build" is no longer needed because Zerolag's own version
is what DBOS resumes and the task carries its build. Drain on shutdown uses the API's lifespan.

### Deploy, versions and Try

- Deploy: check a ready build, create or keep the slug and `zla_` key, issue or keep the `agent`
  token, set `deployed_build_id` and `deployed_status=running`. Undeploy: `stopped`, key and token
  revoked as today. `deploying` stays as a brief state so the Studio doesn't change.
- Release, revert, autonomy rollback and the public `/v1` deploy all already go through
  `deploy._start_deploy`; they become instant.
- Try / Test sessions run the same runtime with `env=preview` and the preview token; rows are
  deleted when the session ends. No preview containers, volumes or reaper of containers.
- Build checks and saved tests (`generate/runner.py`, `versions/runs.py`, the improver, autonomy
  pools) run the candidate's `AgentConfig` in-process, writing `env=preview` rows. Task builds no
  longer start a `uvicorn` subprocess or the gateway relay.

### Removed

- `GET /api/projects/{id}/package.zip`, standalone variants, `knowledge/snapshot.py`, the
  `.standalone/` build files (deleted by a migration), the Studio "Download package" buttons.
- `templates/*/skeleton` (all of it), `templates/_shared`, the vendored-tool and shared-file drift
  tests, template fixtures. `templates/*/template.yaml` stays as the kinds' metadata (or moves into
  the new package; builder's call), and the slot defaults the builder fills stay.
- `runtime/target.py` (Docker target), `runtime/inprocess.py`, `runtime/images.py`, the image
  cache and image tidy, `ZEROLAG_RUNTIME`, `ZEROLAG_DOCKER_NETWORK`, `DOCKER_GID`, the Docker
  socket mount and the `zerolag_agents` network in both compose files.
- Code that exists only for the move from the template: `call_agent`/`get_agent`, the key read
  from container env, `feedback/sync.py`'s polling.
- Copy and docs that promise downloads or agents running without Zerolag (Studio agent list,
  new-agent text, landing page, README, `docs/guide.md`, `CLAUDE.md`, `CONTRIBUTING.md`, the
  levels doc's "Built agents do not depend on the builder" line). Statements about self-hosting
  Zerolag itself stay.

### Migration of existing agents

A one-time command (`python -m zerolag.agents.migrate`), run by the release that still has Docker
access:

1. For each `AgentRuntime` with a deployed container: stop accepting new tasks (409, "Being
   moved; try again in a minute"), wait up to a bounded time for running tasks to finish, then
   read `runs.db` (and `tasks.db`) from the `zl-data-<slug>` volume.
2. Copy runs, conversations, memories, feedback (into `FeedbackItem`, matched by
   `agent_feedback_id` so already-synced items aren't doubled) and tasks with their events,
   items, notes and deliveries into the new tables. Idempotent: running it twice copies nothing
   twice.
3. Tasks still running at the cut-over end `interrupted` with a note; DBOS checkpoints are not
   copied.
4. Switch the agent to the native runtime (same slug, key, token), then remove its container,
   volume and image. Preview containers and volumes are removed outright.
5. A report per agent: rows copied, tasks interrupted, anything skipped and why.

The next release removes Docker access and the Docker code.

### Secrets and the secret key (owner, 2026-12-22)

Agents require `ZEROLAG_SECRET_KEY`, as Delegate, AI employees, custom connections and the
feedback inbox already do. Without it, deploy and Try are refused with a plain sentence ("Agents
need ZEROLAG_SECRET_KEY set.") and the Deploy tab says why; nothing is ever stored in plain text
in its place. The agent's `agent` model token and its webhook secret, which today exist only in
the container's environment, are stored sealed next to `agent_key_sealed` (new
`agent_token_sealed`, `webhook_secret_sealed`; builder's call on names). The migration reads both
out of each container's environment, so webhook receivers' signature checks keep working.
Run, conversation and memory content stays unencrypted, as in today's SQLite files; encrypting it
is the Level 10 encryption design's job.

### Runtime versions: record and test (owner, 2026-12-22)

One runtime serves every agent, so a Zerolag release can change how live agents behave. Guard:

- A `RUNTIME_VERSION` constant in the agents package, bumped whenever a change could alter an
  agent's answers (prompt assembly, tool loop, limits, memory, output checking, task workflow).
  Every run and task records it (`runtime_version` column), next to `build_id`.
- A release check: a command (`python -m zerolag.agents.release_check`) runs the saved tests of
  every deployed agent against the new runtime and compares them with each agent's last result
  on the previous runtime version. A test that passed before and fails now blocks the release
  until fixed or explicitly accepted by the owner; the report names each agent and case. Cost
  is metered as builder/improver test runs are today and shown before it starts.
- The check is part of "Check before merging" for any change that bumps `RUNTIME_VERSION`.
- Revert keeps its meaning (prompt, plan and cases of the version); it does not bring back old
  runtime code. Runs show their runtime version in the Runs page detail.

### Isolation and load

Agents now share the API process. Kept: per-agent in-flight and stream caps (proxy), run
deadline and tool caps (runtime), DBOS queue limits for tasks, the agents' share of the owner's
daily cap. Added *(builder's call)*: a ceiling on concurrent agent runs and running task workers
per owner and for all agents together (settings, with defaults sized for the single prod API
process), refusing with 429 and a plain sentence; a load test in the acceptance checks showing
the Studio and API stay responsive while agents are at the ceiling. Model and tool calls are I/O
and await; no agent code is owner-written, so there is no untrusted code to sandbox. If load
needs it, approach C moves the package into its own service.

## Plans (one after another)

1. **Native chat and io agents + no download.** Tables, runtime, public routes, deploy without
   containers for chat and io, Try/Test and build checks on the runtime, every reader switched
   (activity, feedback, autonomy, hand-offs, evals), download and its UI removed, runtime
   version and release check. **No gap for existing agents** *(builder's call)*: a redeploy of an
   existing chat/io container agent (owner, release, revert, autonomy rollback or `/v1`) first
   copies its SQLite data and secrets with the migration code, then switches it to native; until
   then readers fall back to the container for agents not yet moved. So the migration code for
   chat/io lands in plan 1, and no end user loses memory or history between plans.
2. **Native task agents.** Workflows on Zerolag's DBOS, task tables, SSE, A2A streaming, MCP task
   tools, webhooks, task build checks without the subprocess.
   Existing task containers move on redeploy the same way (interrupting nothing: a task agent
   with running tasks waits for them, bounded, before it moves).
3. **Migrate and remove Docker.** The bulk migration command for every agent not yet moved, then
   removal of containers, skeletons, vendored tools, Docker target, socket, network, compose and
   docs changes, and the container fallback in readers.

## Left to the builder

- Package and table names; whether `template.yaml` moves.
- How the runtime is mounted behind the proxy (ASGI sub-app or direct calls).
- How tests from the skeletons are ported (behaviour tests move to service tests; template test
  suites go).
- Fitting agents' different `concurrency` / `item_concurrency` into DBOS 3.7 queues (one
  `partition_concurrency` per queue), keeping each agent's limits.
- Fixing `FREE_TOOLS` in chat memory (`("clock","calc")` vs the registry's `calculator` and
  `datetime_now`) while porting: use the registry names.
