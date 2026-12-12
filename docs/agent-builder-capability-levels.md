# Agent Builder — Capability Levels

Each level adds to the one before it.
For each level:
- **Agent can** — what the built agent can do.
- **Builder needs** — what the builder must have to build that agent.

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

## Level 5 — Integration agent

> **Built (2026-12-05).** Apps through Composio, browser use through Browserbase, approvals in
> chat, the Assistant for one-off jobs (shown to people as Delegate since 2026-12-12; the code keeps `assistant`), and AI employees: a role, a chat and routines (schedules
> or new mail, by polling) that run inside Zerolag. Notification channels beyond the in-app
> notice, and provider webhooks, are not built yet.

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

## Level 8 — Multi-agent

**Agent can**
- Work as a team of agents, with one coordinating.
- Talk to other agents through A2A.

**Builder needs**
- Split a requirement into roles (researcher, writer, reviewer, etc.).
- An orchestration runtime: hand-offs, parallel work, shared context.
- Trace one task across all the agents.
- Limits on loops, time and cost.

---

## Level 9 — Fully self-evolving agent

**Agent can**
- Find new skills and tools on the internet and add them by itself.

**Builder needs**
- Search for skills and tools (skill repos, MCP registries, GitHub — sources to be decided).
- Check each found skill for safety before use.
- A sandbox to try a new skill without risk.
- Add the skill to the agent, then run its tests.
- Roll back by itself if results get worse.
- Ongoing monitoring of agent quality.

---

## Needed at every level

- Open source, plus a hosted version.
- Built agents do not depend on the builder or its runtime.
- Database and servers on demand, to keep cost low.
- Builder uses skills so agents are built correctly.
- Logs and traces of every step.
- Data kept separate between clients on the hosted version.

---

## Open point

Every agent must be self-evolving, but in this plan learning starts at Level 7.
To decide: ship a basic version early (feedback improves the prompt) from Level 1, or keep it at Level 7?
