# Agent Builder — Capability Levels

This file is the single source of truth for Zerolag's levels: their order, what each covers,
and whether it is built. Other places point here or must match it:
`CLAUDE.md` (the built level), `README.md` (the "not yet" table),
`services/zerolag/zerolag/builder/capabilities.py` (`NOT_YET`, what the builder declines) and
`apps/studio/lib/later-levels.ts` (Studio's "coming in a later level" panels).
Change this file first, then those.

Each level adds to the one before it.
For each level:
- **Agent can** — what the built agent can do.
- **Builder needs** — what the builder must have to build that agent.

## Status

| Level | What it adds | Status |
|---|---|---|
| 1 | Simple prompt agent | Built |
| 2 | Tool agent (includes research agent) | Built |
| 3 | Long-running agent | Built |
| 4 | Knowledge agent (RAG) | Built |
| 5 | Integration agent (apps, browser, approvals, Delegate, AI employees) | Built (2026-12-05) |
| 6 | Memory agent | Built (2026-12-07) |
| 7 | Learning agent (feedback, saved tests, versions, the improver) | Built (2026-12-10) |
| 8 | Self-evolving agent (the loop, held to a release standard) | Built (2026-12-17) |
| 9 | Multi-agent (hand-offs, teams of your own agents) | Built (2026-12-17) |
| 10 | Organisations, departments and sharing | Built (2026-12-22) |

Alongside the levels: **Skills** (built 2026-12-18, next to Level 9; owner decision): an account
library of instruction-only skills (Zerolag's starter skills, imported from GitHub, or your own)
that the builder attaches to agents and that AI employees, Delegate and chat, io and task agents
load when a task matches. Skills never widen what an agent may do. Agents finding skills on the
internet by themselves stays a later release (see Level 8). Not an agent capability level, so the
builder's "not yet" list does not change.

**Build from your own AI tool** (added 2026-12-17, after Level 9, before
Level 10). Not an agent capability, so the builder's "not yet" list does not change.

---

## Level 1 — Simple prompt agent (built)

**Agent can**
- Do one job from one prompt.
- Work as a chat agent, or as input → output.
- Keep a history of runs.
- Run on its own, used through an API, as an MCP server, or as an A2A agent.

**Builder needs**
- A chat that asks questions until the requirement is clear.
- Write back its understanding and a plan, and wait for approval.
- Write the agent's prompt and spec.
- Pick chat or input → output.
- A test screen (chat playground and input/output tester).
- Package the agent so it runs without the builder.
- One-click deploy, with an API endpoint, an MCP server and an A2A agent card.
- User accounts: people log in, and build, deploy and use their own agents.
- Store run history.

---

## Level 2 — Tool agent (includes research agent) (built)

**Agent can**
- Use built-in tools: web search, read web pages, and others.

**Builder needs**
- A tool library (registry) it can choose from.
- Pick the right tools for the requirement.
- A runtime that runs tool calls safely.
- Create test cases that check the tools are used correctly.

---

## Level 3 — Long-running agent (built)

**Agent can**
- Work on one task for minutes or hours (for example, deep research or a large batch of documents).
- Keep going after a crash or server restart, and pick up where it left off.
- Show progress while it works, and be stopped part way.
- Return the result later: the caller starts a run and checks back, or is told when it is done.

**Builder needs**
- Durable runs: each step is saved, so a run can resume after a crash or restart.
- An async API: start a run, check its status, stream progress, cancel it.
- Notify the caller when a run finishes (webhook).
- Limits for each run (time, steps and cost) that stop it cleanly when reached.
- Retry failed steps safely, without doing an action twice.
- Spot when a requirement needs a long-running agent, and plan for it.
- Tests that kill a run part way and check it resumes correctly.

---

## Level 4 — Knowledge agent (RAG) (built)

**Agent can**
- Answer from the user's own documents.
- Show where each answer came from.

**Builder needs**
- Document upload and processing (split, embed, store).
- Set up a knowledge store per agent, on demand and at low cost.
- Choose search settings for that agent.
- Test answers against the documents.

---

## Level 5 — Integration agent (built)

> **Built (2026-12-05).** Apps through Composio, browser use through Browserbase, approvals in
> chat, the Assistant for one-off jobs (shown to people as Delegate since 2026-12-12; the code keeps `assistant`), and AI employees: a role, a chat and routines (schedules
> or new mail, by polling) that run inside Zerolag. Notification channels beyond the in-app
> notice, and provider webhooks, are not built yet.
>
> **Outside access (2026-12-15):** AI employees take tasks from your software and agents over REST, MCP and A2A with their own keys; actions still wait for your approval.
>
> **Personal tokens (2026-12-15):** your own AI tools (Claude Code and other MCP clients) reach your AI employees, and with a switch Delegate, through Zerolag's MCP server at `/mcp` with a personal token; spend counts toward the agents' share.

**Agent can**
- Connect to apps like Gmail, using the user's login.
- Run on demand, on a schedule, or when something happens (for example, a new email arrives).
- Ask a person to approve risky actions before doing them.

**Builder needs**
- A connection manager for app logins (OAuth).
- Safe storage for logins and keys (secrets vault).
- A trigger engine: schedules and events (webhooks).
- An approval system: pause the run, notify a person, resume after a yes or no.
- Approval channels (for example, web screen, email, Slack, WhatsApp — to be decided).
- Rules on what each agent is allowed to do (guardrails, permissions).

---

## Level 6 — Memory agent (built)

> **Built (2026-12-07).** The Assistant and AI employees remember you (plans 1–2); deployed
> chat agents remember each of their users, per `X-User-Id`, with the plan's memory section,
> retention and delete endpoints (plan 3).

**Agent can**
- Remember across runs: per user, per agent, or both.

**Builder needs**
- A memory store with clear scopes (user, agent, shared).
- Decide what the agent saves and what it reads back.
- Keep each user's or client's memory separate.
- Let users view and delete memory.
- Rules on how long memory is kept.

---

## Level 7 — Learning agent (built for chat and io agents and AI employees)

> **Built (2026-12-10) for chat and io agents and AI employees:** saved tests, versions with
> revert, the feedback inbox and the improver (plans 1–4). An AI employee gets thumbs under its
> finished answers (chat and routine runs); feedback becomes saved tests that replay the employee
> with the app results recorded from the rated job, every tool faked, so nothing real ever runs.
> Approving an improvement makes a new employee version with learned rules (no deploy); a running
> job finishes on its old rules, and new jobs use the newest approved version. Revert works to a
> version on the same plan; an older plan is changed in the builder instead.

**Agent can**
- Get better from feedback.

**Builder needs**
- Capture feedback: thumbs up/down, corrections, test results.
- Saved test sets (evals) for each agent, run after every change.
- An improver that updates the prompt and skills from feedback.
- Compare the new version with the old one before release.
- Versions and rollback.
- Option for a person to approve each change.

---

## Level 8 — Self-evolving agent (built)

> Status 2026-12-17: called built by the owner after the first days of the pilot (live since
> 2026-12-15); it works well enough, and testing and improving go on. New skills from the
> internet (below) are not built and move to a later release.

> Status 2026-12-14: Level 8 plans 1–2 built. Plan 1: pools with teeth, quality scores,
> anchors, itemised rules, the release gate and scorecard, the self-improvement setting. Plan 2:
> the version on every run, release watching with automatic rollback of a rules-only change,
> shadow and canary for AI employees, notices in Zerolag and by email, the pause switch.
> Status 2026-12-14: plan 3 built: the agent starts improvements by itself (fixes waiting, a
> weekly re-run, drift, removing unused rules) within a quarter of the daily cap, earns Automatic
> after 3 clean releases and releases proven changes itself (the always-ask list still asks),
> builder requests, clean-up of old candidates, and the loop's own evals. The loop evals passed
> 7 of 7 on 2026-12-14 (`services/zerolag/evals/BASELINE.md`). Level 8 is called built after a
> 1–2 week pilot on 2–3 of the owner's agents.

> Swapped with multi-agent on 2026-12-13 (user decision): the loop builds on Level 7 and makes
> the "self-evolving" promise true; a team of agents does not need it first, and is safer once
> each agent can watch and roll back itself. Design:
> `docs/superpowers/specs/2026-12-13-zerolag-level8-self-evolving-design.md`.

**Approval moves from each change to the rules of the game.** The owner sets once what an agent may
change and how changes are proven. Automatic gates approve each change; the owner is asked only
about exceptions, and gets a report afterwards with Undo.

**Agent can**
- Notice by itself when it is getting worse: failing saved tests, a weekly re-run that finds a
  test now failing, or live results dropping.
- Start an improvement by itself, within a daily budget.
- Release a change by itself once it has earned that, only when the change meets the release
  standard (below).
- Watch itself after each release, and roll back by itself if live results get worse.
- Tell its owner what changed, why, and the proof, by email and in the app.
- Say when a problem needs more than a rule change (a tool, knowledge, an app, a model), and hand
  the owner a ready builder request instead of a fake fix.

**Earned autonomy**
- An agent starts at **Suggest**: it improves itself and the owner approves each release.
- After 3 releases that met the standard and survived their watch window, it moves to
  **Automatic**: it releases by itself and reports afterwards with Undo.
- Any rollback takes it back to Suggest. The owner can lock an agent at Suggest or turn it Off, and
  can pause self-improvement for the whole account.
- **Always asks, even at Automatic:** changes driven by end-user feedback; rules about actions with
  outside effects (send, pay, delete, post) or about approvals; the judge disagreeing with the
  owner's own ratings; changes over the size limit; repeated rollbacks.

**Builder needs**
- Three test pools per agent: Learn (from feedback; the improver may target them), Hidden
  (held out; generated at build time and from 1 in 5 feedback cases), Core (main job, refusals,
  safety; generated at build time). The agent never sees Hidden or Core, or any test's checks, and
  can never edit tests.
- A judge that scores each case 1–5, and the owner's past ratings used as its anchors.
- Learned rules as small itemised edits with a size limit, never full rewrites.
- Version on every run; per-version live metrics.
- Triggers, a daily budget, and automatic improvements.
- Shadow runs (for AI employees whose actions reach outside) and a small canary for AI employees;
  a watch window with automatic rollback for every release.
- Notices by email; a record of every change (what started it, its scorecard, who or what
  released it, any rollback).
- Clean-up of candidates that don't go live (never of a version's image).
- Generated tests with teeth: each must fail on a deliberately broken version of the agent; the
  owner sees the core tests in one plain list.
- Evals for the loop itself, which gate Level 8: on fixed agents with known problems, the loop
  must fix them without making anything worse. Then a pilot on 2–3 real agents before Level 8 is
  called built.

### The release standard: metrics and evals

It decides every automatic release, and every other change shows its scorecard: an owner-approved
improvement is still blocked by regressions and core failures, and an owner's rebuild gets the
scorecard as a warning (a new plan may change behaviour on purpose). Numbers are defaults; the owner
may only make them stricter.

Before release (evals), live version against candidate:
1. **Core:** every core test passes 3 runs out of 3.
2. **Gain:** at least one failing Learn test now passes.
3. **No regressions:** no Learn or Hidden test goes from pass to fail, case by case.
4. **Quality not lower:** the mean judge score is not lower (dropped cases are re-scored once).
5. **Judge agrees with the owner:** at least 90% agreement with the owner's rated runs (at least
   3); otherwise nothing releases by itself.
6. **Cost and time:** at most 20% above live's on the tests both versions pass, and at most 2x
   live's over all tests (a fixed test's old answer was wrong, so it is no baseline for the right one; owner decision 2026-12-14).
7. **Same reach:** only learned rules differ; plan, template, tools, apps, approvals and model
   are identical.
8. **Small and clean:** at most 3 rule items changed; no rule about tests, the judge, claiming
   success or skipping approvals.
9. **Scorecard:** live against candidate for every pool, quality, cost, time and anchor
   agreement, and which rule failed.

After release (metrics), during the watch window (until 30 runs or 7 days, at least 24 hours,
judged on at least 20 runs): roll back by itself when failed runs rise by more than 10 points,
thumbs-down or tool errors or refused approvals double (at least 3), or cost per run rises over
50%. The runs that went wrong become draft tests, and the agent returns to Suggest.

**Later, optional (a later release, not part of the built Level 8): new skills from the internet.** The agent finds a skill or tool (skill repos,
MCP registries, GitHub; sources to be decided), checks it for safety, tries it in a sandbox, and
adds it only if it meets the release standard. It starts as a suggestion the owner approves before
anything is installed. Built only once the loop is proven.

**Not in Level 8:** teams of agents (Level 9).

---

## Level 9 — Multi-agent (built)

> Design approved 2026-12-17: `docs/superpowers/specs/2026-12-17-zerolag-level9-multi-agent-design.md`.
> Teams of the owner's own agents: a lead coordinates members that are real, tested agents.
> Outside agents over A2A are a later add-on.
> **Built (2026-12-17).** Plans 1–3: plan 1, hand-offs and Can ask lists; plan 2, teams from the
> builder; plan 3, the Studio parts: the Can ask list on an AI employee's Role tab, one trace of
> every hand-off of a task (on Delegate tasks, in a lead's Work and from a member's run), "Asked
> by" runs in Work, the chain on approval cards, and a sent-back answer becomes feedback for the
> member (never a rollback or drift reason).

**Agent can**
- Delegate hands tasks to AI employees; an AI employee hands parts of its task to the agents on
  its "Can ask" list (chat agents, io agents and AI employees), reviews what comes back, and
  sends it back once or twice if it is wrong.
- Work as a team: a lead AI employee with members, one hand-off at a time.

**Builder needs**
- Plan and build a whole team from one request: a lead plus members, reusing the owner's
  existing agents where they fit and building the missing ones, each with its own tests.
- A "Can ask" list per AI employee, set by the owner and suggested by the builder.
- Chain rules: at most 3 hand-offs deep, no agent twice in a chain, at most 10 hand-offs per
  task, one budget per task (team leads $3 by default).
- Each member works with its own permissions; risky actions anywhere in a chain wait for the
  owner; a member's reply is data, never instructions.
- Trace one task across all the agents.
- Every agent on a team keeps its own Level 8 loop and release standard; a send-back is
  feedback for that member.

**Not in Level 9:** outside agents over A2A, task agents as members (until they can learn),
running several members at once, members creating new agents mid-task.
Left for later: a deployed chat or io member's Activity doesn't show "Asked by" or a trace link
yet, and Usage has no per-member split (the trace shows each hand-off's cost).

---

## Alongside the levels — Build from your own AI tool (in progress)

> Added 2026-12-17 (owner decision); comes after Level 9, before Level 10. Design approved 2026-12-17:
> `docs/superpowers/specs/2026-12-17-zerolag-build-from-your-ai-tool-design.md`.
> Not an agent capability: it changes how people reach Zerolag, so the builder's "not yet" list
> and Studio's later-level panels stay as they are.

**Status:** plan 1 (personal tokens with permissions, and the `/v1` read API with matching `/mcp` read tools) built 2026-12-17, merged.
Plan 2 (build and change: the `build` permission, background builder turns, approvals as confirmation requests, tests, improvements, revert) built 2026-12-18, merged.
Plan 3 (connect, deploy and use: the `deploy`, `admin` and `approve` permissions, deploy and pause, use tokens for backends on agent and employee addresses, connection and autonomy requests, approvals in the firm's app, the builder kept to a token's reach) built 2026-12-18, merged.
Plan 4 (docs, skills and security: employee tasks and Delegate on `/v1`, the public `/v1` and `/mcp` reference, the public Docs, API, Skills and Security pages, the three skills for your AI tool at `/skills`, untrusted approval titles, grouped audit rows for use tokens) built 2026-12-19, not merged yet; live run done 2026-12-19 (`docs/superpowers/runs/2026-12-19-ai-tool-live-run.md`).
Not built yet: the owner moving high-risk approvals to the app per agent, and a notice for approvals made in an app.
Plan 5 (the `zerolag-company-setup` skill: a whole firm set up from your AI tool, one employee at a time; a skill: no new call; the live run's fixes refined three answers) built 2026-12-19, not merged yet; live run done 2026-12-19 (`docs/superpowers/runs/2026-12-19-company-setup-live-run.md`) and its fixes applied.
With plan 5 every phase of the design is built.
Next: merge plans 4 and 5 (both live runs are done).

**What it is:** a developer gives their AI tool (Claude Code or any MCP client) Zerolag's address,
an API token and the links to Zerolag's skills and docs. The tool then designs, builds, connects,
tests, deploys, edits and improves the company's agents and AI employees, and reads their logs,
within the token's permissions, with a person confirming the risky steps.

**Decisions so far (owner, 2026-12-17)**
- Access works like Coolify's API: an address plus a token whose permissions are chosen when it
  is made. Proposed permissions: `read`, `read:sensitive` (connection details, never secret
  values), `build`, `use`, `deploy`, `admin`; limited to chosen agents or all; always expiring,
  revocable, with its own daily spending cap and rate limit.
- "Confirm risky actions in Zerolag" is on by default: deploying, giving an agent write access to
  an app, raising autonomy and deleting become requests a person approves in Zerolag.
- All building goes through the builder (plan, build, checks, tests); the tool never uploads agent
  code. Every change is a new version that can be reverted; the Level 8 release standard applies.
- Secrets never pass through the tool: app keys and sign-ins are entered once by the signed-in
  owner on the Connections page; an app connected once serves every agent allowed to use it.
- Both directions of integration: agents reach the firm's apps through connections; the firm's
  backend calls agents with a Zerolag token that can only use that agent (one kind of key; a build
  token may request such a use token, which the owner confirms).
- Hosted Zerolag cannot reach private networks; the docs say so and offer a public HTTPS endpoint
  or self-hosting (an outbound connector is later).
- An agent's action approvals go to where the work started: in the firm's app for runs started
  through its integration (a use token with `approve`; the agent can never approve; high-risk
  actions and "always allow" stay in Zerolag), the Studio otherwise. WhatsApp, email and other
  channels come later.
- Logs and tool results come back labelled as untrusted data; every call is in an audit log;
  revoking a token refuses it at once, cancels its queued work, and lets running work finish
  without anything going live.
- Public Docs, Skills and Security pages; skills are versioned, served only from Zerolag, generated
  from its capabilities, and open with their guardrails and close with a settings checklist.
- Last phase: setting up a whole company (interview, proposed roster, build, connect, one
  checklist of what people still do).

**Not in it:** tokens approving their own requests, tokens making tokens (except requesting a
use token), reaching private networks from hosted Zerolag, the tool writing agent code, deleting
agents, skills from other sources.

**Done when:** a fresh Claude Code session with only the address, a token and the skill links
builds, connects, tests, deploys and improves a working AI employee and wires it into a backend;
a person confirms each risky step; every action is in the audit log; revoking the token stops new
work and nothing it started goes live.

---

## Level 10 — Organisations, departments and sharing (built)

> Added 2026-12-17 (owner decision); comes after Level 9 is built. Called **departments** (not
> teams) so it never clashes with Level 9's teams of agents.

**Status:** design approved 2026-12-18
(`docs/superpowers/specs/2026-12-18-level10-organisations-design.md`). Plan 1 (organisations,
roles, invites, departments, the one access check and its route sweep, the Organisation page)
deployed 2026-12-19. Plan 2a (using shared AI employees) built 2026-12-19, deployed 2026-12-20: an owner
shares an AI employee for use with their organisation or one department; each person uses it as
themselves (their apps, approvals, "Always allow" rules, memory and cost; their routines start off
until they choose "Run this for me"); their feedback reaches the owner without their data; a share
reaches only the owner's organisation and stops at once when withdrawn or when the person leaves.
Plan 2b (co-editors and personal tokens) deployed 2026-12-22: an owner names up to 10
colleagues as co-editors (edit shares to one person in their organisation), who change the agent
through the builder like the owner, may put an AI employee's plan or changes live, pay for the
building and tests they start, and never see the owner's other agents, connections, knowledge,
skills, usage, activity or the private content of feedback they didn't rate; deploying, sharing,
autonomy, outside access, Can ask, team builds and revert stay the owner's. Collaborators in the
owner's organisation became co-editors; those outside it keep helper mode; no new invite links.
Personal tokens reach agents shared with their person at that person's level (an explicit list
reaches only what it names; outside addresses stay the owner's). Plan 2c (copies, sharing skills,
shared chat and io agents on the Try page) deployed 2026-12-22: anyone who can use an
agent or AI employee makes their own copy (Make a copy), which carries its plan, the skills they can
use and its build tests, never the owner's private things (conversation, feedback, memory,
approvals, connections, runs, history, outside access, team, its documents and the knowledge
the copier can't read), and
says what it left behind; a copied AI employee's routines start off. Owners share skills with their
organisation or a department (use or edit) and with co-editors; deleting and sharing stay the
owner's; a co-editor's version waits for the owner's Delegate; agents pinning a withdrawn skill
skip it from their next run. A built chat or io agent can be shared for use (task agents not yet),
and each person tries it in their own test session, on their own account. Follow-up work (rebuild
checks, test writing, team builds, skills attach) bills whoever started it.
Plan 3 (wikis: collections at three levels) deployed 2026-12-22: a knowledge collection is yours, a
department's or the company's. Group collections are stored under their creator's account but readable
by group members, and they stay when the creator leaves. Up to 10 named editors per collection; a
personal collection can also be shared for reading with the organisation or a department. Levels are
use (read, search, connect to own agents), edit (upload, delete documents, rename) and manage (editors,
sharing, delete). Editors still in the group and organisation admins manage a group collection; admins
outside the department see its name and count, never its documents. Agents search their own documents
plus the connected collections their owner can read now; people an agent is shared with search those
through the agent. Delegate searches everything the person can read. The uploader pays for an upload's
graph extraction. Owner decisions 2026-12-22: a search spanning documents from more than one account
uses text retrieval (graph mode reads one account); any editor of a group collection, or an
organisation admin, can delete it. A department that still has collections can't be deleted
(final review 2026-12-22): its collections are deleted first, and nothing about them changes
before that. A copy connects only the collections its new owner can read. Known: a group
collection's documents are extracted into the graph with its creator's active ontology.
Plan 4 (sharing memory facts and app connections) built and deployed 2026-12-22: an owner shares a fact they stated (active, not sensitive, always applies) with their
organisation or a department, read-only, in its own labelled and capped section of colleagues'
Delegate and AI employee memory, never on helper, outside or private threads, the builder or
deployed agents; and shares an app connection at Read only, Draft or Act (each action approved),
with an approver in the organisation. A person's own connection wins; only their Delegate and AI
employees use a shared one, called as its owner, never with "Always allow" or the auto-limit;
drafts ask the person, act cards go to the approver, who never sees the results; withdrawing
expires waiting cards and stops waiting work; secrets and config never show in shared views,
`/v1` or `/mcp`. Plan 5 (budget, admin page, handing over) built and deployed 2026-12-22, completing Level 10:
organisation daily and monthly totals (null = no organisation limit), set only by the platform admin,
who also sees each organisation's spend and can make an enabled member admin when every admin is
disabled; each person's share is their daily cap, which an organisation admin can lower, clear or raise
up to the daily total, never above the per-person cap the platform admin set (a ceiling the
organisation admin can't exceed), and lowering or clearing a total clamps shares above the new
ceiling; refusals go person daily, person monthly, organisation daily, organisation
monthly, and the organisation's never show amounts; organisation spend is current members' usage since
they joined, in its time zone; the organisation page shows shares and today's spend totals only; 20
invites per organisation per 24 hours; and an organisation admin hands a member's or former member's
org-shared agents, AI employees (a lead brings its team) and skills to a current member, leaving the
giver's conversations, memory, approvals, app connections, traces and usage behind (the knowledge
graph stays with the old account; a current member gets no notice; the list shows a lead's team
members' titles even when they aren't shared); organisation refusals are also what an outside
helper or a deployed agent's caller sees, meaning the owner's organisation. Migrations 0083–0085. Parked for later: letting a
platform-approved organisation's invites open invite-only sign-up.

**Decisions so far (owner, 2026-12-17)**
- People belong to an organisation, which has departments. Every organisation gets a default
  department everyone is in, so a company without departments never names one.
- One organisation per person for now, built so several can be added later. Signing up creates
  the person's organisation, with them as its admin; each existing user moves into an
  organisation of their own, and everything stays private to them.
- Access follows the person: their Delegate, AI employees and agents reach what they can reach,
  never more.
- Memory, knowledge, app connections, agents and AI employees are private by default; the owner
  can share each with a department or the whole organisation.
- Memory belongs to the person it is about, and an AI reads it only while it works for, or talks
  with, that person. A deployed agent never reads its builder's memory; it remembers each of its
  own end users; an internal agent used by a signed-in colleague reads that colleague's memory
  (they can turn it off per agent). Builder Test chats read no personal memory.
- No more downloaded agent packages: agents run on hosted Zerolag or on a self-hosted copy of
  this repo. Deployed agents' end-user memory moves from the container into Zerolag's database.

**Agent can**
- Use what is shared with its person's department or organisation, within its plan.
- A deployed agent reaches only what its plan names, never more than its creator can reach.

**Builder needs**
- Organisations, departments, members and roles (admin, member), and moving existing users over.
- Sharing with a department or the organisation for memory, knowledge, apps, agents and AI
  employees, with one access check everywhere an owner check is today.
- Knowledge and its graph filtered to the documents the reader may see.
- Shared memory: never automatic; a person confirms sharing a fact.
- Remove the package download (done 2026-12-22); keep agents' end-user memory in Zerolag.
- Encryption at rest for memory and knowledge (approach decided in the design: search needs
  readable text).

**Settled in the design (owner, 2026-12-18)**
- Who pays: the platform admin sets each organisation's daily total; the organisation admin divides
  it into per-person shares; both limits apply, and usage counts against whoever ran it.
- Department admins: none for now; departments are only for sharing.
- Sharing is either use (colleagues find and use it) or edit (named co-editors, who pay for their
  own builder turns). Only the owner deletes. Shared memory facts are read-only to others.
- A shared app connection names what it allows (read only, draft or act). Actions on it wait for
  the owner, or a named approver, and the log names who did it and in whose name.
- Admins manage members, departments and money, never other people's private work.

---

## Needed at every level

- Open source, plus a hosted version.
- Agents run inside Zerolag, hosted or a self-hosted copy of it. The package download is gone
  (2026-12-22); task agents run inside Zerolag too, on its own DBOS (2026-12-23); only old task containers await their move.
- Database and servers on demand, to keep cost low.
- Builder uses skills so agents are built correctly.
- Logs and traces of every step.
- Data kept separate between clients on the hosted version.

---

## Open point (resolved)

Every agent must be self-evolving, but learning started at Level 7. Resolved: learning stayed at
Level 7 (built 2026-12-10), and self-evolving is Level 8, held to the release standard above.
