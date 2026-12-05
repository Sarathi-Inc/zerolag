# Zerolag Level 5 — AI employees that act: apps, browser, approvals, the Assistant (design)

Date: 2026-12-03
Status: approved by the user 2026-12-03 ("works fine")
Builds on: Levels 1–4 (on `main`). Capability levels: `docs/agent-builder-capability-levels.md`
(Level 5 = "Integration agent").

## 1. Intent (the user's words, 2026-12-03)

- **Real AI employees,** not just agents. They work in a chat, follow specific instructions, use the
  person's apps through their own login, work on their own (on a schedule or when something new
  arrives), and **ask in the same chat** when they need approval. Notifications come later.
- **Two first jobs, used as acceptance tests:**
  1. **"Who I know":** go through my email, find the important people, summarise what we discussed,
     and tag what each person is an expert in. Then I ask questions such as "who knows insurance
     law?".
  2. **Documents into Drive:** find my policies, insurance and bank documents, extract their key
     details, and file them properly in Google Drive.
- **1000+ integrations on day 1.** The user is open to paid services that save us running
  integration infrastructure.
- **Browser use from day 1** (the user chose Browserbase).
- **A "Muse- or Grok-like" front door.** The person asks for a job, and Zerolag either does it now
  (one-off jobs) or builds what is needed (an employee for recurring work) and then does it.
- **Evolve the existing system** rather than start again.

## 2. Goals, non-goals, anti-goals

**Goals**
- **App connections:**
  - one connection layer owned by Zerolag;
  - a pluggable provider: **Composio** in hosted Zerolag (1000+ apps, triggers), and a **native
    provider** in the open-source edition (a pieces runner over MIT Activepieces pieces, plus
    first-class Gmail and Drive connectors);
  - risk levels on every action;
  - metering and audit through the tool gateway.
- **Approvals in chat:**
  - a run pauses durably and posts an approval card (approve, reject, or untick items) in the
    employee's or Assistant's chat;
  - the run continues after the answer, and reports back in the same chat.
- **Browser use:**
  - browser tools for agents;
  - a pluggable browser provider: **Browserbase** hosted, **Steel or local Chromium** in the
    open-source edition;
  - our own thin driving loop, so models go through our gateway and approvals are enforced in code;
  - live view and takeover in the chat;
  - saved site logins in our vault.
- **The Assistant:**
  - one front door for one-off jobs, using tools, apps, browser, knowledge, durable runs and
    approvals, with no code generation;
  - it proposes and, with approval, builds an employee when the work is recurring or specialised.
- **AI employees:**
  - a new `employee` shape that is one deployable package: a **role** (goals, instructions,
    allowed apps and permissions), a **chat**, and **routines** (scheduled or triggered durable
    jobs);
  - the builder plans employees;
  - both of the user's jobs work end to end.
- **Triggers:**
  - schedules;
  - "new item" checks by polling (for example Gmail's history API every few minutes);
  - provider triggers when the provider supports them (Composio).

**Non-goals (Level 5)**
- Memory across conversations (Level 6).
- Multiple agents in one role, or teams (Level 8).
- Notification channels (email, Slack, WhatsApp) beyond a simple in-app notice. Approvals happen in
  chat.
- A code or file sandbox (Sheets, PDFs, scripts). This is proposed as the next step after Level 5.
- Google Pub/Sub push for Gmail (managed Google service). We poll instead.

**Anti-goals**
- An agent acting with write, send, delete or buy power without an approval the person can see.
- Credentials or tokens inside prompts, logs or packages.
- Page or app content treated as instructions (prompt injection).
- Lock-in that cannot be undone by reconnecting.

## 3. Constraints

- **Providers** (user, 2026-12-03: "continue using paid Composio … and Browserbase … our focus is
  to build a working agentic system"):
  - **Composio (apps) and Browserbase (browsers) are the only providers in Level 5.**
  - No native connectors, pieces runner, Steel or IMAP work. The former plan 6 is dropped.
  - Self-hosted Zerolag still installs and runs. Self-hosters bring their own Composio and
    Browserbase keys; without keys, those features stay hidden.
  - The thin provider interfaces stay, so a later switch means reconnecting rather than rewriting.
  - CLAUDE.md's hard rule is updated in plan 1 to record this user decision.
- **Custom connections** (user approved 2026-12-03):
  - for apps Composio doesn't cover, plan 1 adds a custom-connection path: an API-key HTTP tool and
    remote MCP servers as extra providers;
  - browser use is the fallback for anything else;
  - all of them go through the same risk levels, approvals, metering and audit.
- **Gmail reading:**
  - uses Composio's Gmail toolkit and trigger;
  - the first-pass scan fetches headers in large pages and opens full messages only for important
    people, to stay within call quotas;
  - plan 1 verifies the key works live, and checks whether Composio's Google app is verified for
    reading Gmail.

- **Project rule change** (user, 2026-12-03, choosing Composio and Browserbase):
  - **Hosted Zerolag may use paid services as pluggable providers.**
  - **The open-source edition stays fully self-hosted,** with OSI licences only.
  - CLAUDE.md's hard rule is updated to say this.
- **Models only through Zerolag's gateway,** browser agent included.
- **Untrusted content:** tool results, app data and web pages are untrusted data in every prompt.
- **Tokens:** OAuth tokens are held by the provider (Composio) or by OpenBao (the native edition).
  Zerolag's database stores only references.
- **Employees run only inside a Zerolag** (user, 2026-12-03: "self hosted is fine, but we don't
  offer downloading employee and deploy separately").
  - Hosted or self-hosted Zerolag, yes. A downloaded, separately deployed employee, no.
  - Plain agents (Levels 1–4) keep their download.
  - Approvals, risk levels, app logins and trigger cursors therefore live only in Zerolag. Nothing is
    duplicated into packages.
- **Self-hosted Zerolag is supported.**
  - The open-source edition gets the native app provider and the self-hosted browser provider
    (plan 6).
  - The default `docker compose` setup and `scripts/check` must keep working with no Composio or
    Browserbase keys. App connections and the browser stay hidden until a provider is configured, and
    tests use fake providers.
- **Access** (user, 2026-12-03): single user now. The owner uses their employees and approves their
  actions. The permission model leaves room for teams later: anyone on the team with access can use
  an employee, and approvals go to the person using it.
  - A deployed employee's REST, MCP and A2A endpoints stay off in Level 5. Its chat in Zerolag is the
    surface.
- **Google and Gmail access** (user, 2026-12-03, from Claude's suggestions):
  - **Hosted:** use **Composio's Google app** for Gmail and Drive. Before relying on it, confirm with
    Composio that it is verified for reading Gmail. Start **Zerolag's own verified Google app**
    (Google verification plus the CASA assessment) in parallel, to be ready before a public launch.
  - **Narrowest permissions everywhere:** `drive.file` for Drive, which is not restricted. Gmail
    reading is restricted whatever scope is chosen.
  - **Self-hosted Gmail options**, offered in this order:
    1. **IMAP with an app password**, which needs no Google review (stored in OpenBao);
    2. **Google Takeout (mbox) import** for a one-time history scan;
    3. **the installer's own Google app**: "Internal" for Google Workspace (no review), or "Testing"
       for personal use (100 users, re-login every 7 days).
- **Free tiers for development only:**
  - Composio Free has 5 connections and 10k calls/month;
  - Browserbase Developer is $20 for 100 h;
  - production needs paid plans (Browserbase Startup is about $99/month for 500 h, then $0.10/h).

## 4. Research summary (2026-12-03)

- **imo** (the user's earlier project) reached "200+ apps" by renting Composio, plus Zapier MCP.
  - **Worth reusing:** three meta-tools (list apps, list actions, run action) instead of thousands
    of tool schemas; per-agent and per-user connection separation.
  - **What it lacked:** approvals, event triggers, a refresh lock, and vendor independence.
- **Open-source catalogues:**
  - Activepieces pieces: about 750, MIT, apart from its `ee/` folders;
  - ACI.dev: 98 apps, Apache-2.0;
  - MCP servers: uneven quality.
- **Rejected:** n8n (sustainable use), Nango (ELv2), Pipedream (source-available, and being
  acquired), Merge, Unified and Paragon (cost or lock-in).
- **Managed:** Composio ranked first for agents (1000+ apps, triggers, own-OAuth option, enterprise
  self-host), with Nango Cloud as a lower-lock-in fallback. No provider lets you export tokens, so
  switching means reconnecting.
- **Browsers:** Browserbase is the most mature service (sessions, live view, stealth, proxies).
  Steel is Apache-2.0 and self-hostable, so it is the open-source edition and exit path. Browserless
  is SSPL (rejected).
  - The agent libraries are browser-use (MIT, popular, benchmark claims disputed), Stagehand (MIT,
    custom model gateway undocumented) and Skyvern (AGPL, anti-bot cloud-only).
  - None of them has human approval gates out of the box. We build a thin loop on Playwright over
    CDP.
- **Honest framing:** "1000+ on day 1" means 1000+ apps **available**. About 20–40 will be
  first-class (tested, with good descriptions).

## 5. Approaches considered

- **A. Zerolag owns connections, approvals, browser control and triggers; providers are pluggable
  (chosen).** Secrets and safety live in one place, and switching providers means reconnecting, not
  rewriting.
- **B. Each employee package carries its own logins.** Rejected: secrets would sit in every package,
  and the login, refresh and safety logic would be duplicated.
- **C. Build on a whole integration platform** (Activepieces running as a second product, or n8n).
  Rejected: licences, token custody in another database, and two products to run.

## 6. Decisions

### 6.1 Connections

- **The interface** (`ConnectionProvider`):
  - `list_apps()`
  - `list_actions(app)`
  - `connect(owner, app) -> auth_url`
  - `status(owner, app)`
  - `execute(owner, app, action, args)`
  - `subscribe(owner, app, trigger)`
  - `disconnect`
- **Implementations:** `ComposioProvider` (hosted, first) and `NativeProvider` (open-source edition:
  a pieces runner plus first-class Gmail and Drive, with tokens in OpenBao, refresh under a lock).
- **The Connections page in Studio:**
  - search over the full catalogue;
  - a Connect button for each app;
  - status (connected, expired, reconnect);
  - which employees use each connection.
- **Per-employee allowlist:** an employee or the Assistant can use only the apps and actions its
  role allows.
- **Risk levels:**
  - every action is classed `read`, `write`, `send`, `delete` or `pay`, from provider metadata
    plus our own overrides;
  - unknown actions count as `write`;
  - `read` runs freely, and everything else needs approval unless the person has granted a standing
    permission for that action.
- **Agents see three meta-tools** (`apps_list`, `app_actions`, `app_run`) through the tool gateway.
  Metering, audit (who, what and when, with arguments redacted) and rate limits apply.

### 6.2 Approvals in chat

- **When a run reaches a risky step,** it records a pending approval and pauses durably (DBOS). It
  then posts an **approval card** in the chat with:
  - a summary;
  - items that can be unticked, for batch steps;
  - a preview (for example the file list, the email draft, or a browser screenshot);
  - **Approve**, **Reject** and **Edit** buttons.
- **The answer** resumes the run with exactly the approved items. A rejection ends the step, and the
  run continues with "skipped".
- **Expiry:** approvals expire after a configurable time (default 7 days) and the run ends cleanly.
- **Standing permissions:** "always allow `drive_upload` for this employee" is an option on the card
  and can be revoked in the employee's settings.

### 6.3 Browser use

- **The interface** (`BrowserProvider`):
  - `create_session(profile)` returning a CDP URL plus a live view URL;
  - `save_profile`
  - `close`
- **Implementations:** `BrowserbaseProvider` (hosted, first) and `SteelProvider` / `LocalProvider`
  (the open-source edition).
- **Our thin driving loop:**
  - the model goes through our gateway;
  - Playwright drives the browser using an accessibility snapshot plus a screenshot when needed;
  - the tools are `open`, `act` (click or type), `extract` and `done`.
- **Gated actions:** submitting, buying, sending or deleting pause for approval with a screenshot.
  The gate is enforced in code: any form submission and any click on a button classified as a
  commit action.
- **Saved logins:** browser profiles are stored encrypted per owner. Passwords never go into
  prompts.
- **Stuck runs:** when the agent is stuck (a login, 2FA or a CAPTCHA), it posts **"Take over in live
  view"** in the chat and waits.
- **Limits:**
  - per-run browser minutes (default 15, maximum 60);
  - browser-hours metered against the owner's daily cap, alongside model cost.

### 6.4 The Assistant (one-off jobs)

- **Runtime** (Claude's call): the Assistant is a **built-in employee**, so it shares plan 5's
  employee runtime, which is durable on DBOS and can wait days for approvals. It is not a second
  engine.
- **A single built-in Assistant per account,** with a chat in Studio. Each job is a durable run using:
  - web tools and knowledge (the account's knowledge bases);
  - app meta-tools under the account's connections;
  - browser tools;
  - approvals.
- **It plans visibly:** a short plan shown in the chat, then progress updates, then the result.
- **Builder tool:** for recurring or specialised work it proposes **"Create an AI employee for
  this"**, and on approval calls the builder with a drafted plan.
- **No code generation for one-off jobs.** It runs on a general runtime inside Zerolag.

### 6.5 AI employees

- **A new template `employee`.** One package is a chat plus routines, both durable on DBOS:
  - **role:** name, goals, instructions, allowed apps and actions, standing permissions;
  - **chat:** where the person talks to the employee, and where it reports and asks for approvals;
  - **routines:** scheduled jobs (cron) and triggered jobs (new item in an app, by polling or a
    provider trigger), each with its own limits;
  - **outputs:** messages in its chat, writes to knowledge bases (for example "People I know"), and
    app actions (with approval).
- **The builder** plans employees (role, routines, apps, outputs and approvals) and writes test
  cases.
- **Acceptance tests:** the user's two jobs. Claude's calls on what counts as passing:
  - **"Who I know":**
    - the first pass covers the last 12 months of mail, paged durably so it can resume;
    - "important" is ranked by how often and how recently mail is exchanged, both directions
      counting, with automated senders and newsletters excluded;
    - one profile per person is written to a knowledge base "People I know";
    - pass when, on the seeded test mailbox, the known experts come back for questions such as
      "who knows insurance law?" with citations to their profiles.
  - **Documents into Drive:**
    - attachments are read with Level 4's document pipeline (Docling) to extract key details;
    - the employee proposes the folder layout and file names, and the person approves them in the
      approval card;
    - pass when, on the seeded account, every seeded policy, insurance and bank document is filed
      with the correct details after one approval.
  - **Testing:** CI uses a seeded test account with recorded provider responses. Before merging,
    there is one live check on the user's own account, with permission.

### 6.6 Triggers

- **Schedules** run inside the package (DBOS scheduled workflows), so downloads keep them.
- **"New item" triggers:**
  - polling through the provider, every 5 minutes by default (Gmail history ids, Drive changes
    tokens), with cursors stored durably;
  - Composio triggers when available, delivered to a signed Zerolag webhook and forwarded to the
    employee.
- **Note (2026-12-05, plan 5):** employees run inside Zerolag on the shared job runtime, not as
  packages (user decision), so schedules are a DBOS tick in the API. Composio triggers are parked:
  local Zerolag has no public URL, and polling covers the acceptance jobs.

### 6.7 Studio

- **Connections page.**
- **Assistant chat,** with approval cards, a live view link, and progress.
- **Employee chat and settings:** role, routines, permissions, runs.
- **An approvals inbox:** a list across the account. Notifications come later.

## 7. Steps (one plan each)

| Plan | Delivers |
|---|---|
| 1. Connections | CLAUDE.md rule update (Composio + Browserbase by user decision); custom connections (API-key HTTP, remote MCP); the interface, a fake provider for tests and the Composio provider; Connections page; risk levels; meta-tools through the gateway; audit |
| 2. Approvals in chat | Durable pause and resume; approval cards; standing permissions; expiry; approvals inbox |
| 3. Browser use | The interface and Browserbase provider; our driving loop; gated commits; live view and takeover; saved profiles; metering |
| 4. The Assistant | One-off jobs end to end; visible plans; builder hand-off for recurring work |
| 5. AI employees | `employee` template (chat and routines); triggers (schedules, polling, Composio); builder support; the user's two jobs as acceptance tests |

## 8. Left to the builder

- Exact table schemas.
- How risk levels are inferred from provider metadata.
- The polling cadence within the default.
- The snapshot format for the browser loop.
- Card layouts within the existing Studio design system.

## 9. Risks

- **Composio pricing and quality.** Mitigated by a fixed-price negotiation before launch, the
  provider interface, and Nango as a fallback.
- **Google restricted-scope verification.** Plan the CASA assessment early for our own Google app.
- **Web automation against sites' terms of service** (LinkedIn, banks, Google). Users own that
  choice in our terms; the most sensitive actions are blocked by default.
- **Prompt injection from email and web pages.** Untrusted wrapping everywhere; gates are in code,
  not in prompts.
- **Cost:** browser vision tokens and proxies. Metered, capped per run and per day.
