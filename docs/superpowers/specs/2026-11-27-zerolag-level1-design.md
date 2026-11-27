# zerolag — Level 1 design: simple prompt agents

Date: 2026-11-27
Status: draft, awaiting approval
Scope: Level 1 of `docs/agent-builder-capability-levels.md`

---

## 1. Intent

zerolag is a builder that turns a plain-language conversation into a
working AI agent. The agent is real code the user owns, and it runs
without zerolag. We build zerolag from scratch, one testable capability
at a time, raising how complex the agents can get one level at a time
(the nine levels in the capability doc).

Level 1 proves the whole loop on the simplest agent: **describe → clear
requirement → approved PRD → generated agent → tested → packaged →
deployed with an API → runs recorded.** Every later level adds to this
loop and does not replace it.

The Something builder (`docs/BUILDER_SYSTEM_PROMPT.md`,
`docs/BUILDER_ACCURACY.md`) is a reference for lessons only. No code or
prompt text is copied. The main lesson we keep: **gates are enforced in
code, not left to the prompt.** The platform checks the model's work and
does not trust what the model says it did.

## 2. Goals, non-goals and anti-goals

**Goals (Level 1)**

1. A chat that asks questions until the requirement is clear, then writes
   a **compact PRD** and waits for the user to approve it.
2. Pick the right **template** for the requirement (Level 1 has two:
   `chat` and `io`, input → output).
3. Generate the agent from the approved PRD: its spec, its prompt and its
   test cases.
4. Check the generated agent in code, and send failures back to the
   model to fix.
5. A test screen: a chat playground for `chat`, an input/output tester for
   `io`, plus the PRD's test cases run against the agent.
6. Package the agent as a standalone folder and container that runs with
   zerolag switched off.
7. One-click deploy to a zerolag-run Docker host. The deployed agent can
   be used three ways, all with one API key: a **REST API**, an **MCP
   server**, and an **A2A agent** (user, 2026-11-27).
8. Store every run the deployed agent handles (run history).
9. Logs and traces of every builder step and every agent run.
10. A builder eval set from day one, so a change to the builder's prompt
    or model can be shown to help or hurt.
11. **Accounts:** people sign up, log in, and build, deploy and use their
    own agents. Each person's projects, agents, runs and keys are kept
    apart from everyone else's.
12. **Cost control:** all model calls go through zerolag's Claude key and
    are metered per user, with spend limits.

**Non-goals (later levels)**: tools (L2), long-running runs (L3),
documents and RAG (L4), OAuth, schedules and approvals (L5), memory (L6),
learning from feedback (L7), multi-agent teams (L8), self-evolving (L9),
voice agents (a later template), end-user login for deployed agents,
billing and payments, teams or shared workspaces, a public hosted service
on remote servers (Level 1 is multi-user but runs on one machine),
mobile.

**Anti-goals: failures even if it technically works**

- A built agent that needs zerolag, or its runtime, to run.
- One user being able to see, call or change another user's projects,
  agents, runs or keys.
- One user being able to run up unlimited model spend.
- The builder writing agent files before the PRD is approved.
- The builder reporting "done" without the platform's checks passing.
- An agent whose behaviour can't be tested from its PRD.
- Level 1 decisions that force a breaking change at Level 2 or 3 (API
  shape, run records, template format).

## 3. Constraints

- Open source and self-hostable. Infrastructure must be OSI-licensed (Postgres,
  not Redis; OpenBao, not Vault, when secrets arrive at L5).
- Models: **Claude for both the builder and the built agents** for now
  (user, 2026-11-27: it is the best at coding so far). Switch between
  Haiku 5.5 and Sonnet 5.5 based on the task. zerolag's Anthropic key
  lives in the repo-root `.env`, and users don't bring their own key in
  Level 1.
- **Other models later** (user, 2026-11-27): users and agents will be able
  to use other providers' models. Level 1 ships Claude only, but nothing
  may hard-code Anthropic outside one adapter (§5.12).
- The default kubectl context on this machine is another project's
  production cluster. Level 1 deploys to Docker only and never calls
  kubectl.
- Cost matters: small default model for agents, and a cached builder
  prompt prefix that stays unchanged within a session.

## 4. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| **A** | **Templates + fill.** A fixed, tested code skeleton for each kind of agent. The builder model writes only the PRD, spec, prompt and test cases into slots the template declares. Later levels add slots for real code (tools, connectors). | Reliable and cheap. Most of the code is tested once, not regenerated per build. Grows into a coding agent level by level. | **Chosen** (user, 2026-11-27) |
| B | The model writes the whole agent codebase each build. | Matches the "coding agent" vision immediately, but Level 1 gains nothing from it and every build needs heavy checking. | Rejected for L1 |
| C | One shared runtime reads a spec (v1 / Something model). | Breaks "agents run without the builder". | Rejected |

**User direction on A:** there are **many templates**, and the builder
picks one from the requirement. For example, a voice agent needs a
different template, which changes the questions asked, the PRD fields,
the test screen and the API. The template system is designed for that
from the start, even though Level 1 ships only `chat` and `io`.

## 5. How it works

```
user ─► clarify (template-aware questions)
          │
          ▼
   PRD draft (compact, schema-checked) ─► user approves ─► PRD v1 locked
                                                             │
          ┌──────────────────────────────────────────────────┘
          ▼
   generate: model fills template slots (spec, prompt, test cases)
          ▼
   checks in code ──fail──► issues back to model (max 3 rounds)
          │ pass
          ▼
   render package ─► preview container ─► test screen + test cases
          ▼
   deploy ─► container on zerolag host ─► URL + API key
          ▼
   every call recorded as a run (history + trace)
```

### 5.1 Project states, owned by the server

`clarifying → prd_ready → prd_approved → generating → generated → deployed`

- The server holds the state, not the model. Each builder tool declares
  the states it may run in. A call in the wrong state is **refused in
  code**, with a message telling the model what to do instead.
- Tool permissions are **default-deny**. A test fails if a new tool is
  not classified.
- Changing an approved PRD creates a new, immutable PRD version. It needs
  approval again and moves the project back to `prd_approved` for
  regeneration.
- `generated` is reached only when every check passes, never because the
  model said it was finished.

### 5.2 Templates

A template is a folder in the repo, `templates/<name>/`:

```
templates/chat/
  template.yaml        manifest (below)
  skeleton/            the agent's code, rendered with Jinja from the spec
  checks.py            template-specific checks (optional)
  tests/               the template's own tests (run in zerolag CI)
```

`template.yaml` declares:

- `name`, `version`, and a one-line `fits` description used to pick it.
- `prd_fields`: extra PRD fields this template needs, beyond the common
  ones, each with a JSON Schema. Voice would add `voice`, `language` and
  `greeting`.
- `questions`: the questions the clarifying chat must settle for this
  template.
- `slots`: the files the model may write (e.g. `prompt.md`, `agent.yaml`
  fields, `tests/cases.yaml`). The model cannot write anything outside
  them.
- `test_screen`: which test screen the UI shows (`chat`, `io`, later
  `voice`).
- `api`: which API contract the deployed agent exposes.

**Picking a template:** the builder calls `list_templates` (name, `fits`
line, version) early in the conversation and proposes one. The PRD
records `template: <name>@<version>`. The server rejects a PRD that names
an unknown template, or that lacks the template's required fields. The
user sees the choice in plain words in the PRD ("a chat agent", "a
one-shot tool") and approves it with everything else.

**Level 1 templates:**

- `chat`: multi-turn conversation. The agent keeps the conversation's
  messages and sends them with each call.
- `io`: one input → one output, with input and output shapes declared in
  the PRD. Output can be text or JSON matching a declared schema.

The generated package records its template name and version, so a later
zerolag can offer to upgrade an agent to a newer template version.

### 5.3 The compact PRD

Structured data, stored as JSON and shown as a short page. The common
fields:

| Field | Meaning |
|---|---|
| `name` | agent name |
| `job` | one sentence: what it does, for whom |
| `template` | `chat@1` or `io@1` |
| `input` | what the agent receives (for `io`, with a shape) |
| `output` | what it returns (for `io`, with a shape: text or JSON schema) |
| `rules` | behaviour the agent must follow (3–10 short lines) |
| `out_of_scope` | what it must refuse or not do |
| `tone` | how it sounds |
| `examples` | 3–5 test cases (below) |
| `model_tier` | `small` or `standard`, picked from how complex the job is (§5.12) |

Plus the chosen template's `prd_fields`.

**Examples become tests.** Each example has an input (or a short
conversation for `chat`) and **deterministic checks**, not an exact
expected output: `contains`, `not_contains`, `regex`, `json_path_equals`,
`json_schema_valid`, `max_length`. Example: "input with no total →
output contains 'not found', and does not match a currency amount." Model
grading is left out of Level 1.

The server validates the PRD against its schema (common fields plus the
template's). The builder submits it with `submit_prd`. An invalid PRD is
refused, with the errors sent back to the model.

### 5.4 Builder agent

- A Python service running a tool-using loop on the Claude API.
- **System prompt:** written fresh for zerolag. It covers the role, plain
  user-facing language, how to clarify, when to stop asking (every PRD
  field settled), and the state rules. The template details are **not**
  in the system prompt. They come from tool results (`list_templates`,
  `read_template`), so the cached prompt prefix stays unchanged as
  templates are added.
- **Level 1 tools:** `ask_choices` (clickable option cards), `list_templates`,
  `read_template`, `submit_prd`, `write_slot`, `report_done` (runs the
  checks), `run_tests`. Each has its allowed states. There is **no
  `deploy` tool**: deploying is the user's button only (§5.8). The
  builder may suggest it in chat.
- **Builder model:** start with Claude Sonnet 5.5. Try Haiku 5.5 against
  the builder evals, and switch if it clears the bar.

### 5.5 Checks after generation (`report_done`)

Deterministic, in this order:

1. `agent.yaml` is valid against the spec schema and matches the PRD
   (template, model tier, input/output shapes).
2. `prompt.md` exists, isn't empty, and has no `TODO`, `FIXME`,
   placeholder or lorem ipsum.
3. `tests/cases.yaml` parses and covers every PRD example.
4. The template renders without errors, and the template's own `checks.py`
   passes.
5. The package builds into a container image, starts, and answers its
   health check.
6. Every test case runs against the started agent and passes. Model
   output varies, so a case that fails is rerun once. Pass on the rerun
   = passed, marked *flaky* and shown as a warning. Fail twice = a real
   failure, sent to the fix loop.

Failures go back to the model **in the same turn**, up to 3 fix rounds.
After that, the build stops and the user is told plainly which test
cases fail and why. Each test case's status is computed by the platform,
not reported by the model.

### 5.6 The generated agent package

```
<agent-name>/
  agent.yaml          spec: name, template@version, model, input/output shapes
  prompt.md           the agent's system prompt
  tests/cases.yaml    test cases from the PRD
  app/                rendered template code (Python, FastAPI)
  Dockerfile
  .env.example        MODEL_PROVIDER, MODEL, API key, AGENT_API_KEY, DATABASE_URL
  README.md           what it does, how to run it, how to call it
```

- **No zerolag dependency.** The agent depends only on public packages:
  FastAPI, an HTTP model client, and SQLAlchemy for run history.
  `docker run` with the `.env` filled in is all it needs.
- **Models:** Claude only in Level 1, behind the agent's model adapter
  (§5.12). `agent.yaml` names the model as `provider/model` (e.g.
  `anthropic/claude-haiku-5-5`), never as a bare name. The agent reads `MODEL_API_KEY` and an optional
  `MODEL_BASE_URL`. When deployed on zerolag, these point at zerolag's
  model proxy with a per-agent token (§5.11). When downloaded, the owner
  sets their own Anthropic key and the agent calls Anthropic directly.
  Either way, nothing in the agent depends on zerolag.
- **API (both templates):**
  - `POST /v1/runs` → `{run_id, status, output}`. For `io`, the input is
    checked against the declared shape.
  - `POST /v1/conversations` and `POST /v1/conversations/{id}/messages`
    (`chat` only). Each message is one run.
  - `GET /v1/runs/{id}` and `GET /v1/runs?limit=&cursor=` (history).
  - `GET /health`.
  - **MCP:** `/mcp` (streamable HTTP, official `mcp` Python SDK, MIT).
    `io` exposes one tool, `run`, whose input schema is the PRD input
    shape. `chat` exposes `send_message(conversation_id?, message)`. Every
    MCP call is recorded as a run.
  - **A2A:** an agent card at `/.well-known/agent-card.json` (name, job,
    one skill, auth scheme) and the A2A `message/send` endpoint
    (`a2a-sdk`, Apache-2.0). An A2A context maps to a `chat`
    conversation. Every call is recorded as a run.
  - Auth for all three: `Authorization: Bearer <AGENT_API_KEY>`.
  - All three surfaces call the same run function, so behaviour and run
    history are the same whichever one is used. The deploy smoke test
    calls the agent once through each surface.
- **Ready for Level 3:** a run always has an `id` and a `status`
  (`succeeded | failed`, with `queued | running | cancelled` reserved).
  Level 1 runs are synchronous. Level 3 adds "start now, check back
  later" without changing these endpoints.
- **Run history:** each run stores id, created time, status, input,
  output, model, input and output tokens, latency, error and
  conversation id. It is stored in the agent's own database: SQLite by
  default, Postgres if `DATABASE_URL` is set.
- **Traces:** structured JSON logs for every run, using OpenTelemetry
  field names, so an OTel exporter can be added without changing them.
  The full OTel export comes later.

### 5.7 Test screen (web UI)

- A web UI with the builder chat, the PRD page (with an approve or
  request-changes button), and the test screen.
- The test screen talks to a **preview container** of the rendered
  package, the same image that gets deployed, so what is tested is what
  ships.
- `chat` → playground. `io` → a form built from the input shape, showing
  output and run details. Both show the test cases with pass/fail, and a
  button that reruns them.

**Premium UI** (user, 2026-11-27): the experience should match the
polish of Claude.ai and ChatGPT. We follow their *principles*, and copy
none of their branding, names, logos or exact visuals:

- **The conversation is the centre.** One calm, centred column
  (~720px), a composer fixed at the bottom that grows as you type, and
  nothing on screen that the current step doesn't need.
- **Work appears beside the chat, not instead of it.** The PRD, the test
  screen and the agent's files open in a side panel next to the
  conversation, as Claude's Artifacts and ChatGPT's Canvas do. The chat
  stays visible.
- **Always show progress, never a bare spinner.** Builder replies stream
  token by token. Tool steps show as short, plain status lines ("Writing
  the plan…", "Running 4 test cases…") that collapse when done.
- **Quiet visual language.** Neutral greys with one accent colour, one
  type family (Inter, OFL), 15–16px body text with generous line height
  and whitespace, and soft radii. Light and dark themes follow the
  system setting.
- **Choices are clickable.** Clarifying questions appear as option cards,
  with "something else" always available as free text.
- **Fast and calm.** Optimistic updates, skeletons in the shape of the
  content, motion of 150–200ms, and `prefers-reduced-motion` respected.
- **Keyboard first.** Enter sends, Shift+Enter adds a new line, Cmd/Ctrl+K
  opens the project switcher, Esc closes panels.
- **Accessible.** WCAG AA contrast, visible focus rings, labelled
  controls, and screen-reader announcements for streamed replies.
- **Empty states guide you.** A new project opens with one inviting
  prompt and 3–4 example agents to start from.
- **Plain words.** No framework or code vocabulary in the interface
  unless the user asks for code.

Stack for the UI: Next.js + React, Tailwind CSS, shadcn/ui on Radix
primitives, and lucide icons (all MIT/ISC licensed). Plan 2 sets the
design tokens and core components (chat thread, composer, option cards,
side panel, status lines) before any page is built.

### 5.8 Deploy

- Deploy is a **UI action by the user**, never a model tool. It runs only
  in `generated` or `deployed`, and only after the latest test run
  passed.
- Level 1 target: **the same machine as the builder**, through the local
  Docker socket. Agents are served at `http://<agent>.localhost` by Caddy.
  A remote host with a real wildcard domain and TLS is a later step, kept
  possible by putting deploys behind one `DeployTarget` interface. Deploy
  builds the image, starts or
  replaces the container, routes `https://<agent>.<zerolag-host>`
  through a reverse proxy (Caddy), and creates `AGENT_API_KEY`, shown to
  the user once.
- Redeploying replaces the container. The previous image is kept for a
  manual rollback.
- **Download package** (zip) is always available. That is the "runs
  without zerolag" path.
- Hosted multi-tenant runtime, scale-to-zero, Kubernetes: later.

### 5.9 Builder data and evals

- Builder state lives in Postgres: projects, PRD versions, builder turns
  (every tool call, its input, its result and its duration), generated
  files, test runs and deployments.
- **Builder eval set** (`evals/builder/`): each case is a hidden brief.
  A simulated user (an LLM) plays someone with that brief, and the
  builder runs until it submits a PRD. Each case is scored
  deterministically: PRD valid, right template, required facts from the
  brief present in the PRD, number of questions within a limit, no build
  attempted before approval. Later steps add "generated agent passes its
  own test cases".
- **Starting set and bar:** 10 briefs (5 `chat`, 5 `io`, from vague to
  detailed), drafted by Claude and reviewed by the user. A model clears
  the bar with: valid PRD with the right template on ≥ 9/10, ≥ 80% of
  each brief's required facts present on average, ≤ 6 questions asked on
  average, and **zero** build attempts before approval (a hard fail). The suite runs locally (CI minutes are limited) and
  the score is recorded with each prompt or model change.

### 5.10 Accounts and isolation

- Sign up and log in with email and password (hashed with argon2), using
  server-side sessions in Postgres. Login with GitHub or Google (OIDC) is
  a later addition, behind the same session layer.
- Every builder row (projects, PRD versions, turns, files, test runs,
  deployments, agent API keys, usage) carries `owner_id`. Every query is
  scoped by owner in one data-access layer. Handlers never write raw
  owner checks.
- **Isolation tests:** for every API route, user B gets a 404 on user A's
  resources. A test fails if a new route has no isolation test.
- Deployed containers are labelled with owner and agent. Each user has a
  limit on deployed agents (default 5, configurable).
- Agent API keys: shown to the owner once, stored hashed, and can be
  rotated or revoked from the UI.

### 5.11 Model proxy and spend limits

- zerolag runs a small **model proxy**: an Anthropic-compatible endpoint
  holding zerolag's real key. The builder, preview containers and
  deployed agents all call it. Deployed agents use a per-agent token, so
  the real key never enters an agent container.
- Every call is metered (tokens and cost) against the owner and, when
  there is one, the agent.
- Limits: a daily spend cap per user (default $5, configurable by an
  admin) and a per-agent requests-per-minute limit. Over the cap, the
  proxy refuses with a clear error. The builder and the test screen show
  "daily limit reached" in plain words.
- The user sees today's spend in the UI.

### 5.12 Models: tiers, providers and complexity

**Tiers, not model names.** Builder steps and agents ask for a **tier**.
A config table in zerolag maps each tier to a `provider/model`:

| Tier | Level 1 model | Used for |
|---|---|---|
| `small` | `anthropic/claude-haiku-5-5` | default: single-purpose, short, well-defined jobs (classify, extract, summarise, translate, FAQ chat) |
| `standard` | `anthropic/claude-sonnet-5-5` | multi-step reasoning, long or nuanced writing, analysis, coaching and advisory chat, strict structured output over messy input |
| `large` | **disabled** (user, 2026-11-27) | Opus is restricted for now. The tier exists in the format but maps to no model, so turning it on later is one config line |

**Picking an agent's tier from complexity** (modelled on Something's
`model_router.py`):

- **The model reports facts, and code decides the tier.** The builder
  fills a `complexity` block in the PRD with yes/no facts about the job:
  `multi_step`, `long_or_nuanced_writing`, `strict_structured_output`,
  `long_input` (over ~30k tokens), `high_stakes` (financial, legal,
  medical, advisory) and `user_facing`. A fixed, tested rule in code maps
  them to a tier. Any of the first five → `standard`, otherwise →
  `small`. The model never names a tier or a model itself.
- The PRD shows the result in plain words ("fast and low-cost, because
  it's a short single-purpose job" / "smarter, costs more, because it
  gives advice on money"). The user can override the tier before
  approving. The override is recorded.
- **Picking a model for a tier** follows a fixed order: the agent's
  provider (Anthropic in Level 1) → any configured provider with a model
  in that tier → **one tier down**. It never silently picks a more
  expensive tier. A tier with no model available is a clear error, not a
  quiet fallback.
- **Opus is off.** The server refuses any PRD, spec or proxy call that
  names `large` or an Opus model. If a user asks for "the best model",
  the builder explains that the smartest option available is the
  standard tier. When `large` is turned on later, it is enabled only when
  the user asks for it by name, never on the builder's own judgement
  (lesson from Something: auto-picked Opus made agents 5× more
  expensive). This is checked in code.
- After the first test run, the test screen shows each test case's cost
  and latency, and offers "try the other tier". It reruns the test cases
  on that tier so the user can compare before deploying.

**Model catalog (one place).** `models.yaml` in zerolag lists every
model: id (`provider/model`), the provider's API model name, tier,
input and output price per million tokens, context size, output limit,
and tool and image support. The router, the proxy's cost metering, the
PRD's cost hint, spec validation and the UI all read it. A wrong model
name or price is fixed by editing config, with no code change. Prices are
used for estimates and limits. Usage is counted from the provider's own
token counts.

**Checked at every boundary.** The tier and model are validated when the
PRD is submitted, when the spec is written, and again by the proxy on
every call. A stale prompt or a hand-written tool call cannot slip in a
disabled or unknown model.

**A cheap model for side work.** Internal helper calls use the `small`
model from the same provider: the simulated user in builder evals,
summaries of long builder sessions, and (later) any model-graded checks.
This keeps the agent's chosen model for the agent's actual job.

**Built so other models slot in later:**

- **One adapter interface** in the agent template (`generate(messages,
  system, model, max_tokens, output_schema?) → text/JSON + usage`) and in
  the builder. Level 1 has an Anthropic implementation only. Adding a
  provider means adding one implementation and a row in the tier table,
  with no template or PRD change.
- The **model proxy routes by provider prefix**, and meters cost from a
  per-model price table, so non-Claude models fit the same limits.
- A downloaded agent can switch to another model by editing `MODEL` in its
  `.env`, once its template version has that provider's adapter.
- **Choosing a model per request, inside one agent**, is a later addition
  (Something never had one either; its router ran only at build time):
  for example, easy messages go to `small` and hard ones to `standard`.
  The way is kept open: `agent.yaml` holds `models: {default: <tier>}`, a
  map, so a `router` entry can be added without changing the format.
- Builder steps use the same tiers: clarify, PRD and generate can each be
  set to a tier in config, and the builder evals decide the defaults.

## 6. Build order: one testable capability per step

Each step ends with something demonstrable and its tests.

1. **Repo skeleton + accounts:** Python services, web UI, Postgres via
   Docker Compose, `.env.example`, test setup, sign-up and login,
   owner-scoped data layer and isolation tests, and the model proxy with
   metering and limits.
2. **Templates core:** manifest schema, `chat` and `io` templates,
   rendering, and the templates' own tests. A rendered agent runs from a
   hand-written spec and answers over REST, MCP and A2A.
3. **Clarify → PRD → approve:** builder loop, state machine, default-deny
   tool gate, PRD schema and versions, chat UI and PRD page. Builder
   evals start here.
4. **Generate + checks:** slots, `report_done`, the fix loop.
5. **Test screen:** preview container, playground, io tester, test cases.
6. **Package + deploy:** Docker host deploy, Caddy routing, agent API
   keys, a smoke test through REST, MCP and A2A, and zip download. The
   UI shows how to connect: a curl example, an MCP client config and the
   A2A card URL.
7. **Run history and traces** viewable from zerolag for deployed agents.
   The agent's own `GET /v1/runs` already works from step 2.

## 7. Decided calls (made by Claude; correct any)

- **Users** (user, 2026-11-27): individuals sign up, log in, build, deploy
  and use their own agents over API, MCP or A2A. The chat uses plain
  language, and the output is real code a developer can own.
- Login: email and password first, OIDC later.
- Model proxy with per-agent tokens. Default limits: $5 a day per user,
  5 deployed agents per user.
- **Stack:** Python with FastAPI for the builder and the agents. Web UI in
  Next.js with React. Postgres for the builder. SQLite or Postgres for the
  agents. Caddy for routing. Docker Compose locally.
- PRD examples use deterministic checks only at Level 1.
- Fix loop capped at 3 rounds.
- Deploy is the user's button only, not a model tool.
- Flaky test cases: one rerun, then a real failure.
- Deploy target: the local Docker host at `*.localhost`. Remote and public
  come later, behind a `DeployTarget` interface.
- Builder eval bar: as set out in §5.9.
- Builder model: start with Sonnet 5.5, try Haiku 5.5 through evals.
  Switching is a config value per builder step, so clarifying could run
  on Haiku while generation runs on Sonnet if evals support it.
- Agent default model: Haiku 5.5 (small tier). The builder proposes a
  higher tier from the job's complexity, and the user can change it.
- Opus is restricted: the `large` tier is disabled, and the server and
  proxy refuse it.
- Tier → model mapping in config. One adapter interface, so other
  providers come later without changing the format.

## 8. Left to the builder (implementation)

Folder layout inside services, ORM and migration tooling, UI component
library (it must be MIT or similar), exact JSON Schemas, Jinja helper
conventions, reverse-proxy details, and how the preview container's
lifecycle is managed.
