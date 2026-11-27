# Zerolag — completing Level 1 (design addendum)

Date: 2026-11-27
Status: approved in conversation (user, 2026-11-27: "ok please do it")
Builds on: `2026-11-27-zerolag-level1-design.md` (the Level 1 design),
`2026-11-27-zerolag-multi-provider-design.md`, and
`2026-11-27-zerolag-studio-ui-design.md` (the UI prototype, merged).

## 1. Intent

Make Level 1 real end to end so the user can test it properly. A signed-in
person describes an agent. A real builder asks questions and writes the
compact PRD. The person approves it, the agent is generated and checked,
tested against a real running agent, deployed with REST, MCP and A2A
endpoints, and its runs and costs are visible.

**Hard rule (user, 2026-11-27):** if a request goes beyond Level 1, the
builder says plainly that it can't do that yet, and lists exactly what it
can do. The UI says the same thing wherever a beyond-Level-1 feature
appears.

## 2. The Level 1 capability list (one source of truth)

`GET /api/capabilities` (public) returns the list, which the builder prompt and
the UI both use:

- **Can build:** chat agents and one-shot input → output agents, each
  driven by one prompt and a set of rules.
- **Checked:** every agent is tested against example cases from its plan
  before it's marked ready.
- **Use it anywhere:** deployed agents get a REST API, an MCP server and
  an A2A agent card, behind an API key.
- **History:** every run is recorded with its cost.
- **Models:** Claude Haiku 5.5 and Sonnet 5.5, and OpenAI GPT-6 Luna, Terra
  and Sol (the enabled catalog models; computed from the catalog).
- **Not yet** (each with the level it arrives in): tools and web search
  (L2), long-running tasks (L3), documents and knowledge (L4), app
  integrations such as Gmail or Slack, schedules and approvals (L5),
  memory (L6), learning from feedback (L7), teams of agents (L8), finding
  new skills on its own (L9), and voice agents (a later template).

## 3. Enforcing the limits

- **In the prompt:** the builder's system prompt includes the list. A
  request that needs anything under "Not yet" gets a short reply: what it
  can't do yet, the "can build" list, and an offer to build the closest
  Level 1 version.
- **In code:** the PRD schema has no place for tools, sources,
  integrations, schedules or memory. `template` must be `chat` or `io`. A
  submitted PRD that mentions those features in `rules` is still a valid
  prompt-only agent, so nothing beyond Level 1 can ever be built.
- **In the UI:** the Knowledge, Tools, Browser, Skills, Memory and Schedule
  tabs, the Integrations page, and the composer shortcuts (Attach,
  Knowledge, Tools, Browser, Skills, Schedule) stay visible. Each shows a
  calm "Coming in a later level" panel with the same list, and no sample
  data. The Overview capability cards for those features say "Later level".

## 4. Decisions (approved)

1. **Deployed-agent addresses** go through the Zerolag API at
   `http://localhost:8000/agents/<slug>/…` (`/v1/runs`, `/mcp`,
   `/.well-known/agent-card.json`). Zerolag forwards them to the agent's
   container on the internal Docker network. No Caddy. This replaces Level 1
   design §5.8's `<agent>.localhost`.
2. **Starting agent containers:** the `api` container gets the Docker socket
   mounted, for **local use only**. That is root-equivalent on this
   machine; it is documented and never used for a shared or hosted
   deployment.
3. **Builder model:** Claude Sonnet 5.5 through the Zerolag gateway, with a
   per-user `builder` model token, so the builder's spend is metered and
   capped like any other call.
4. **The app talks to the API through the same origin:** Next.js rewrites
   `/api/*` to the API (`API_URL`, default `http://localhost:8000`). Session
   cookies stay first-party, and there is no CORS.
5. **Real data replaces sample data screen by screen.** Once a screen is
   wired, its sample records are removed, so there are no fake agents next
   to real ones. The "Prototype" tag goes when the last screen is wired.
6. **Conversation turns are request/response in step 2.** A builder turn
   returns the new messages when the model finishes, and the UI's
   streaming text animates them. Token-by-token streaming can come later.

## 5. Steps (one plan each; the user tests after each)

| Plan | Delivers |
|---|---|
| **2. Builder + sign-in** | real accounts in the app; projects, conversation and PRD versions in Postgres; the builder loop (questions, checklist, PRD, scope limits); approve; capability list; "later level" states; sample agents removed |
| **3. Generate + check** | `chat` and `io` agent templates (FastAPI app: REST, MCP, A2A, run history, model via the gateway); generation from the approved PRD; checks and test cases with a fix loop; real build progress |
| **4. Test + deploy** | agent containers (preview and deployed); a per-agent model token and API key; the Test tab talks to the real agent; Deploy with REST/MCP/A2A forwarded through `/agents/<slug>/…`; zip download |
| **5. Usage + history** | Activity tab from the agent's run history; Usage and Settings tokens from the real API; the Prototype tag removed |
