# Zerolag Level 2 — Tool agents (design)

Date: 2026-11-28
Status: draft for the user's approval
Builds on: Level 1 (complete, merged): `2026-11-27-zerolag-level1-design.md`,
`2026-11-27-zerolag-l1-completion-design.md`; capability levels in
`docs/agent-builder-capability-levels.md` (Level 2 = "Tool agent (includes
research agent)").

## 1. Intent

Level 1 agents can only talk: one prompt, one model, no outside world. Level 2
lets an agent **use built-in tools while it works**. It can search the web,
read public pages, fetch public data, calculate exactly, and know today's date.
The agent decides by itself, mid-answer, when to call a tool, and answers with
sources. This unlocks research agents and every agent that needs fresh public
information or exact numbers.

The user is following the original schedule (user, 2026-11-28: "lets follow
the original schedule only"). App integrations that need the user to sign in
(Gmail, Slack, Composio and the like) stay in **Level 5**. Level 2 is built so
those, and the user's own MCP/API tools, plug in later without redesign (user,
2026-11-28: "tools can be extended later, correct?" — yes).

## 2. What it unlocks

- **Research agents:** "summarise the latest on X, with sources".
- **Comparison and lookup agents:** product prices, competitor pages, company
  background from public sites.
- **Fact-checkers:** "is this claim true? show evidence".
- **On-demand briefs** for news or a topic. Scheduled runs are Level 5.
- **Support agents that read a public docs site live.** Uploaded knowledge is
  Level 4.
- **Exact quote, price and time-zone helpers**, using the calculator and the
  date/time tool.

## 3. Goals, non-goals, anti-goals

**Goals**
- A **tool library**: a registry of built-in tools, each defined once by name,
  description, input schema, output shape, limits, cost and safety rules.
- The **builder picks tools from the requirement**. It shows them in the plan,
  where the person can approve or remove them, and writes test cases that
  check tool use.
- **Agents run a tool-use loop** on both templates (`chat`, `io`), within
  strict per-run limits.
- **Tools run safely and are fully accounted for**:
  - metered against the owner's daily cap;
  - shown in Usage;
  - every call recorded in the run history and Activity.
- **Agents stay independently deployable.** A downloaded package runs with no
  Zerolag dependency.

**Non-goals (Level 2)**
- Sign-in app integrations (Gmail, Slack, Composio): Level 5.
- Long-running tasks: Level 3.
- The person's own documents: Level 4.
- Browser automation (clicking through sites like a person): later.
- The person adding their own MCP server or API tool: planned extension, not
  Level 2.
- A code sandbox: planned extension, not Level 2.
- Push-to-GitHub: planned; it needs a GitHub connection, so it comes with
  Level 5 or as an add-on once connections exist.

**Anti-goals**
- A tool that can reach Zerolag's internals, the agents network, private
  addresses or cloud metadata.
- Web page text taking over the agent (prompt injection). Page and search text
  are data, never instructions.
- Provider keys inside agent containers when they run on Zerolag.
- Silent spend: every tool call is metered, and a call that would pass the
  daily cap is refused.

## 4. Constraints

- **Open source, self-hostable infrastructure** (standing rule): SearXNG
  (AGPL-3.0) runs as a compose service. Hosted providers are optional and keyed
  through `.env`, like the models.
- **Product name** is Zerolag. Only containers, volumes and networks labelled
  `zerolag.managed` are touched (Docker safety rules from Level 1).
- **The Level 1 hard rule carries over**: requests beyond the current level get
  "I can't build that yet" plus the exact capability list. The list now
  includes Level 2 tools, and "Tools and web search (Level 2)" moves from
  *Not yet* to *Can build*.

## 5. Approaches considered

| | How tools run | Trade-off |
|---|---|---|
| **A. Zerolag tool gateway** (chosen) | The agent calls `POST {ZEROLAG}/tools/<name>` with its existing model token, and Zerolag runs the tool | Keys stay in Zerolag; central metering, limits, safety and recording; new tools need no agent rebuild. Downloaded agents need a standalone mode. |
| B. Tools inside each agent | Tool code ships in the template and calls providers directly | Fully self-contained, but keys and safety code are copied into every agent, metering is weak, and a tool fix means rebuilding every agent (imo's weakness) |
| C. Zerolag tools as an MCP server | Agents connect to Zerolag over MCP | A standard protocol and the future Level 5 path, but more moving parts now |

**Chosen: A** (user, 2026-11-28: "go with A"). Tool definitions are shaped so
they can later also be exposed as an MCP server (C) with a thin layer.

## 6. Decisions

### 6.1 Built-in tool library (Level 2)

| Tool | Input | Output | Notes |
|---|---|---|---|
| `web_search` | `query`, `num_results` 1–10 (default 5) | `[{title, url, snippet}]` and `provider` | SearXNG by default; Tavily as fallback (6.2) |
| `read_page` | `url` | `{url, final_url, title, text, truncated}` | Public http(s) only, readable text extracted, ≤ 100 KB text |
| `fetch_json` | `url` (GET only), optional `query` params | `{status, json}` or a plain error | Public endpoints only, no auth headers, ≤ 256 KB, JSON content types only |
| `calculator` | `expression` | `{result}` | Safe arithmetic evaluator; no Python `eval` |
| `datetime_now` | optional `timezone`, optional `convert: {time, from, to}` | `{now, timezone}` / `{converted}` | IANA zones |

Every tool is a registry entry with: `name`, `description` (the model sees
it), `input_schema` (JSON Schema, strict), output shape, `timeout_s`,
`max_calls_per_run`, the cost function, and `runs_in` (`gateway` and/or
`standalone`).

### 6.2 Search providers

- **SearXNG is the default** (user, 2026-11-28): a `searxng` service in
  `docker-compose.yml`, internal network only, JSON output enabled, sensible
  engines.
- **Tavily is the fallback** (user, 2026-11-28: "SearXNG default with Tavily
  fallback"). If a SearXNG search errors, times out or returns no results, and
  `TAVILY_API_KEY` is set, Zerolag retries the same query on Tavily. Without
  the key, SearXNG works alone. The result records which provider answered.
- **Providers sit behind one `SearchProvider` interface**, so others (Brave,
  Exa) are one adapter each.
- This follows imo's approach of platform-paid search
  (`agents_core/skills/web_search.py`, Tavily, key injected into agent
  containers), minus its weakness: here the key never enters agent containers
  when they run on Zerolag.

### 6.3 The tool gateway (approach A)

- **Endpoint:** `POST /tools/{name}` on the Zerolag API, authenticated with
  the agent's existing `zlm_` token (preview or agent purpose; dev tokens too,
  for testing). The body is the tool input. The response is
  `{ok, result | error, provider?, cost_usd, latency_ms}`.
- **Errors are plain sentences** the model can read and recover from. A tool
  failure never fails the run by itself.
- **Order of checks:**
  1. token
  2. the tool is enabled for this agent (from its plan)
  3. input schema
  4. per-run call limit (the agent sends a run id header; the gateway counts
     per token and run)
  5. daily cap
  6. per-agent rate limit (shared with the model gateway)

  Then the tool runs, then metering.
- **Metering:** a new `tool_events` record (owner, agent, token, tool,
  provider, cost, latency, status, created_at). Usage gains a "Tools" source
  and a per-tool breakdown. SearXNG costs $0. Tavily is recorded at its
  configured price (`ZEROLAG_TAVILY_COST_USD`, default from Tavily's published
  price, verified at implementation time).
- **Limits (defaults):**
  - 10 tool calls per run;
  - 20 s per call;
  - `read_page` ≤ 100 KB extracted text from ≤ 5 MB fetched;
  - `fetch_json` ≤ 256 KB;
  - up to 3 redirects, each hop re-checked.

### 6.4 Safety

- **Public destinations only** for `read_page` and `fetch_json`:
  - DNS is resolved and **every** resolved address checked against private,
    loopback, link-local, multicast, CGNAT, metadata and IPv6 equivalents;
  - the check runs on every redirect hop;
  - the connection is made to the checked IP (no DNS rebinding);
  - the agents network, compose service names and Zerolag's own host are
    refused by name too.
- **Content types:**
  - `read_page` accepts HTML and text;
  - `fetch_json` accepts JSON only;
  - anything else gives a plain error.
- **Prompt-injection posture:**
  - tool output reaches the model as a tool result, clearly delimited;
  - the agent's system prompt (template) states that tool results are
    untrusted data and never instructions;
  - no tool can act on the outside world in Level 2: all tools are read-only.
- **The calculator** is a parser and evaluator for arithmetic only.

### 6.5 Agents (templates)

- **Both templates gain a tool-use loop** using Anthropic-format tools,
  through the existing model adapter:
  - at most 10 tool calls per run;
  - tool results are fed back;
  - the final answer is text, or JSON for `io` with an output schema.
- **A tool adapter in the package has two modes:**
  - **On Zerolag** (`ZEROLAG_TOOLS_URL` set): calls the tool gateway with
    `MODEL_API_KEY` (the agent's token).
  - **Standalone** (downloaded): runs the tools locally.
    - `web_search` uses `SEARCH_PROVIDER=searxng|tavily`, `SEARXNG_URL` and
      `TAVILY_API_KEY` (fallback as in 6.2);
    - `read_page`, `fetch_json`, `calculator` and `datetime_now` run in the
      agent with the same public-only rules (a small shared module, copied
      into the package and drift-tested against Zerolag's).
- **The agent's enabled tools** are listed in `agent.yaml`. The model is only
  offered those.
- **Run history** records each tool call: name, input (truncated), status,
  latency, provider and cost. Activity shows them under each run.

### 6.6 Builder

- **The PRD gains `tools: [tool_name]`**, picked from the requirement. It is
  shown in the plan panel in plain words ("Can search the web and read pages"),
  and the person can remove a tool before approving.
- **The builder prompt gets the tool library** (names and plain descriptions)
  from the registry. Asking for an unknown tool is impossible (enum).
- **New test-case check kinds**, evaluated from the run's tool trace:
  - `used_tool: <name>`
  - `did_not_use_tool: <name>`
  - `cites_url` (the reply contains at least one URL that appeared in this run's
    tool results)
  - `max_tool_calls: N`
- **Generation:** the builder writes the system prompt with tool guidance
  (when to search, cite sources). Case runs use the real tools through the
  gateway, metered as test spend.
- **Scope:** the capability list and `decline_out_of_scope` update. "Tools and
  web search" moves to *Can build*; sign-in apps stay *Not yet (Level 5)*.

### 6.7 Studio

- **The Tools tab becomes real:** the agent's enabled tools, what each does,
  and calls in the last 30 days.
- **The Browser tab** stays "Coming in a later level" (browser automation),
  with a line that reading pages is available under Tools.
- **The plan panel** shows the tools section.
- **The build progress** test cases show tool checks.
- **The Test tab** shows tool steps inline: "Searched 'x' → 5 results", "Read
  example.com".
- **Activity run detail** lists tool calls.
- **Usage** adds the Tools source and a per-tool table.

### 6.8 Download and GitHub

- **The zip** (`GET /api/projects/{id}/package.zip`, already built) includes
  the tool adapter. Its README documents both modes and the standalone `.env`
  settings.
- **Push to GitHub** is a planned extension (see non-goals). The package
  already has a repo-ready shape.

### 6.9 Settled after the builder check (Claude's calls, 2026-11-28)

1. **Which tools a token may call.** Every preview or agent token records
   the tool list of the build it was issued for (`model_tokens.tools`, set
   when the case runner, a test session or a deploy issues it). The gateway
   checks the token's own list, never "the latest plan", so a test session on
   a newer draft and the deployed older build each get exactly their own
   tools. `dev` tokens (the person's own API tokens) may call every tool.
2. **Run time budget.** The template loop has a **120 s deadline per run**.
   When it is reached, the agent stops calling tools and answers with what it
   has, saying so. The case-run attempt timeout rises to 150 s. The build
   timeout stays 15 min. The README notes that tool agents can take up to
   about 2 minutes per call, so REST, MCP and A2A callers should allow that.
3. **Counting.** Tool calls get their **own** limit: 10 per run, plus 120 per
   minute per agent. They do not use up the model gateway's 60 per minute.
   `tool_events` is its own table, but the **daily cap sums model and tool
   spend**. When the cap is reached, every call is refused, model and tools
   alike, including $0 tools, so behaviour stays simple and predictable.
4. **Tests with a live web.** For tool agents, the builder writes cases that
   check the **tool trace and the shape** of the answer (`used_tool`,
   `cites_url`, `max_tool_calls`, format, refusal rules), not volatile facts.
   If search is unavailable, meaning SearXNG is down and no Tavily key is set,
   the build ends as **build_failed with a plain cause**: "Web search wasn't
   available, so the tests couldn't run — try again." It is not reported as
   failing test cases.
5. **A downloaded agent works out of the box.** The zip ships a
   `docker-compose.yml` that runs the agent together with its own SearXNG.
   `SEARXNG_URL` points at it by default, and Tavily is optional through
   `TAVILY_API_KEY`. Run alone, without SearXNG or a key, `web_search` returns
   a plain error the model can explain.
6. **Where calculator and datetime run.** On Zerolag, **every tool goes
   through the gateway**, so Usage, the Tools tab and Activity see all calls
   uniformly; they cost $0. In standalone mode they run inside the agent.
7. **Multi-turn citations.** `cites_url` counts URLs from the current turn's
   tool results. Chat history replays text only, as in Level 1, and storing
   past tool steps per turn is deferred.

## 7. What's left to the builder (implementation)

- SearXNG engine selection and settings (JSON format, rate limits, which
  engines).
- The HTML-to-text extractor library: an OSI-licensed one, e.g.
  trafilatura (Apache-2.0) or readability-lxml.
- The exact Tavily request and cost (current API and price at implementation
  time).
- The tool-events schema and migration.
- How the run id travels from the agent to the gateway (header name).

## 8. Steps (one plan each; the user tests after each)

| Plan | Delivers |
|---|---|
| **1. Tool gateway + library** | registry; `web_search` (SearXNG + Tavily fallback), `read_page`, `fetch_json`, `calculator`, `datetime_now`; safety; metering; SearXNG in compose; live search test |
| **2. Tool agents** | template tool-use loop + adapter (gateway and standalone modes), run-history tool trace, tool check kinds, builder picks tools (PRD `tools`), capability list update; live build of a research agent |
| **3. Studio** | Tools tab, plan tools section, tool steps in Test/Activity, Usage tools breakdown, docs |
