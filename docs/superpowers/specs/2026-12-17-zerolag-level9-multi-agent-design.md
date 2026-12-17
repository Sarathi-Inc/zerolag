# Level 9 — Multi-agent (teams of your own agents) — design

Date: 2026-12-17. Status: draft for the owner's review; the builder check's questions are answered.

## Why

Level 8 made each agent dependable on its own: tested, versioned, improving and rolling back by
itself. The owner now wants agents to work together: Delegate hands work to AI employees, and an
employee hands parts of its work to other employees and agents, instead of one agent trying to do
everything. Asking the builder for "a researcher, a writer and a reviewer, with one coordinating"
should give a working team, not a decline.

Success: the owner asks for a team once, approves one team plan, and gets a lead employee whose
members are real, tested agents. Every hand-off is visible in one trace, costs stay inside one
budget, and nothing a member does surprises the owner (risky actions still wait for approval).

## Decisions the owner made (2026-12-17)

1. **Coordinator and members (approach B).** A team is a lead plus members, and every member is
   a real Zerolag agent or AI employee with its own saved tests, versions and Level 8 loop. No
   throwaway helpers spawned on the fly (approach A, Claude Code style), and no peer-to-peer
   swarm (approach C).
2. **Delegate uses employees; employees use other employees and agents.** Hand-offs can chain
   (Delegate → employee → employee/agent), within the limits below.
3. **Own agents only.** Members are the owner's own agents inside Zerolag. Outside agents over
   A2A are a later add-on (an allow-list, data-leaving rules, outside calls as approval-gated
   actions).
4. **A "Can ask" list, set by the owner, like apps.** Each employee lists the agents it may hand
   work to. The builder suggests it; the owner edits it. Delegate may ask any of the owner's
   agents.
5. **The builder plans and builds the whole team.** A team request gets one team plan: a lead
   employee plus members, reusing the owner's existing agents where they fit, building the
   missing ones one after another, each with its own tests, then filling in the lead's Can ask
   list.

6. **Members are chat agents, io agents and AI employees.** Task agents have no Level 7–8
   loop yet (`autonomy/routes.py:57`), so they join teams only once they can learn; a
   long-running "researcher" role is an AI employee.
7. **One hand-off at a time in Level 9.** A caller waits on each hand-off before the next
   (today's job loop, `runtime.py:862`); running several at once is a later step.
8. **Team leads default to $3 per task**, set by the builder on the lead's run limits and
   editable; Delegate's own tasks stay at $1. All spend still counts toward the daily cap.

## Goals

- Delegate and AI employees can hand a piece of work to another of the owner's agents and use
  the answer.
- Callees: AI employees (a new task for that employee) and deployed chat and io agents (a call
  to their live, deployed version). Not task agents (decision 6).
- The builder turns a team request into a team plan and builds it.
- One trace per task across every hand-off; one budget per task.
- Every member keeps its own Level 8 loop; a poor hand-off result becomes feedback for that member.

## Non-goals

- Outside agents over A2A (later add-on, decision 3).
- Members spawning new agents while working. If a needed agent doesn't exist, the builder
  proposes building it (in a builder conversation), never mid-task.
- Deployed chat, io or task agents as callers. They run on their own without Zerolag (a rule at
  every level), so they can't call back into it; only Delegate and employees, which run inside
  Zerolag, hand off.
- Collaborators (helper mode) handing off. Helper threads keep their current limits (my call:
  keeps sharing rules simple; can be opened later).
- A visual team editor or org chart beyond the Can ask list and the trace.
- Shared team memory. Each agent keeps its own memory as today.

## Anti-goals (failure even if it works)

- A hand-off unlocks something the caller couldn't do itself (an employee without Gmail gets
  Gmail by asking one that has it, without the owner's approval of that action).
- Loops or fan-out that burn the daily cap (A asks B asks A; one task spawning dozens of calls).
- A member's reply treated as instructions by the caller (prompt injection passed along a chain).
- The owner can't tell which agent did what, or what a task cost in total.
- A team that passes its tests while its members are never really exercised.

## Constraints (from the code and the rules)

- Employees and Delegate run as jobs on the durable job runtime (`assistant/runtime.py`:
  `start_job`, DBOS workflows, `AssistantJob`). A job can pause on a `Wait` (registered waiter)
  as it does for approvals and browser runs; a waiting job doesn't take a running slot.
  Per owner: `MAX_RUNNING_JOBS = 3`, `MAX_WAITING_JOBS = 20`; outside and helper jobs have
  their own caps. A hand-off must use this runtime: no new runtime.
- Outside tasks already enter an employee through one intake (`outside/intake.py`, `EmployeeTask`)
  with limits, idempotency and events. A hand-off to an employee is a new kind of caller on the
  same path where it fits.
- An employee is activated on approval and never built (`EmployeePlan`, `EMPLOYEE`); chat, io and
  task agents are built packages deployed as containers on `zerolag_agents`.
- Employee saved tests replay in-process with every tool call faked (`employees/replay.py`);
  hand-offs must be fakeable the same way, so tests never call real agents.
- Models only through the gateway, metered to the owner's daily cap (agents' share).
- Tool results are untrusted data (`wrap_untrusted`), in every prompt.
- Memory's trust rule (`memory/store.py: decide_status`): saves after outside data wait for
  approval.
- Plain-sentence errors; a request's writes committed before its response.
- The levels doc is the source of truth: Level 9's entry is updated first, then `CLAUDE.md`,
  README, `builder/capabilities.py` (`NOT_YET`: "Teams of agents" moves to can-build) and
  `apps/studio/lib/later-levels.ts`. The builder eval case `agent-team` changes from decline
  to plan.

## Approaches considered (how a team works)

- **A. Temporary helpers, like Claude Code subagents.** The coordinator spawns a helper with a
  brief; it disappears after. Quick and flexible, but helpers have no tests, memory or Level 8
  loop, so nothing proves them: against "work you can hand over and stop checking". Rejected.
- **B. Coordinator and real members (chosen).** Members are built, tested agents; the lead
  assigns, members submit, the lead reviews and accepts or sends back. Slower to set up, but every
  member is proven and keeps improving.
- **C. Agents handing work to each other freely (no coordinator).** Hard to trace, easy to loop.
  Rejected.

Who decides which agents an employee may call: **owner-set Can ask list (chosen)** over open
access (any employee calls any agent), which is harder to test and predict.

What the builder does with a team request: **plan and build the whole team (chosen)** over
"connect existing agents only".

## Design

### 1. Hand-offs

The caller (Delegate or an employee) gets one tool per agent it may ask, named after the agent
(for example `ask_research_agent`), described by the callee's job line and input. My call: one
tool per callee (clearer to the model and to tests) rather than one `ask_agent(name, …)` tool;
the builder may choose otherwise if the tool count gets large.

The tool call:

1. Checks the chain rules (below). A refusal is a plain-sentence tool result, not an error.
2. Starts the work:
   - **AI employee:** a new task for that employee, marked as coming from the caller, with the
     caller's request as input. The callee runs as an ordinary employee job with **its own**
     apps, knowledge, approvals and rules.
   - **Chat or io agent:** one call to its live deployed version (a single message or input),
     authenticated with the agent's own key read from its container's environment, as Activity
     already does (`runtime/activity.py:127`), so no existing agent needs a redeploy.
3. Returns a `Wait` on the hand-off, so the caller pauses without holding a running slot.
4. When the callee finishes, the caller gets the result as **untrusted data** (`wrap_untrusted`),
   with the callee's name, status (done, failed, stopped, refused) and cost.

**Review and send back.** The caller may send a result back once with what to fix (my call:
at most 2 send-backs per hand-off; the third result is final). A send-back is a new turn in the
same callee task (employee) or a new call with the earlier answer attached (chat/io/task).

**Members can't be drafts.** Only an employee that is active, or an agent that is deployed, can
be asked. A member that is paused, turned off or not deployed gives a plain refusal the caller
can work around ("The Writer agent isn't deployed.").

### 2. Chain rules

Every hand-off belongs to one **root task** (what the owner, a routine or an outside caller
started). The root carries the chain.

- **Depth:** at most 3 hand-offs below the root (Delegate → A → B → C). Deeper asks are refused.
- **No cycles:** an agent can't appear twice in one chain (A → B → A is refused). The same agent
  may be asked again later in a different branch.
- **Budget size:** a lead's runs default to $3 (decision 8); a root started from Delegate
  uses Delegate's $1 unless the owner raises it.
- **Fan-out:** at most 10 hand-offs per root task in total (my call; builder may tune), and the
  normal per-job step limit still applies to each job.
- **One budget:** the root task's money limit is shared. Each hand-off's limit is what is left of
  the root's budget (and never more than the callee's own limit); every member's spend counts
  against it and against the owner's daily cap. When it runs out, the chain stops cleanly and
  the caller gets a "budget used up" result.
- **Slots:** a caller waiting on a hand-off doesn't take a running slot, so a chain 3 deep
  doesn't block itself. Hand-off jobs count as the owner's own jobs, except under an outside
  root task, where they count as outside jobs (so one outside key can't fill the owner's own
  slots). Today `start_job` refuses at 3 running jobs (`runtime.py:717`); my call: the
  hand-off waiter retries the start until a slot frees or the hand-off's time runs out, and a
  job resuming from a wait checks for a slot too (today it doesn't, `runtime.py:1239`).
- **Stopping:** stopping the root stops every job below it, and their pending approvals expire.
  A member paused or turned off mid-task stops its job (the caller gets "stopped"); a member
  taken off a Can ask list finishes the task it is on.
- **Questions:** a member that needs to ask something (`ask_person`) returns the question to its
  caller as a result. The caller answers from what it knows (as untrusted data to the member)
  or asks upward; only the root's agent asks the owner. A member never waits on the owner for
  a question mid-chain.
- **Time:** a hand-off waits at most as long as the callee's own limit plus approval waits;
  the caller can't wait forever on a stuck member.

### 3. Permissions and safety

- **Each member works with its own permissions only.** Asking an employee that has Gmail doesn't
  give the caller Gmail, and the callee doesn't get the caller's apps. Any send, pay, delete or
  post anywhere in the chain waits for the owner, as today.
- **Approval cards show the chain:** "Writer employee, asked by Sales employee, for Delegate's
  task 'Follow up with Acme'".
- **A request from another agent is not the owner speaking.** For the callee, the caller's
  input is treated like an outside task's input: memory saves that follow from it wait for
  approval (the existing trust rule); it can't change routines, plans or Can ask lists. My
  call: the callee may still read its own memory of the owner (the chain was started by the
  owner's own work), unlike outside tasks, which get none.
- **Replies are data.** The caller sees every result inside the untrusted-data wrapper, and its
  prompt says so.
- **Can ask list counts as reach in Level 8.** An employee with a Can ask list is treated as
  reaching outside for shadow runs (today only `plan.apps` counts, `autonomy/shadow.py:77`),
  and a rule change that mentions a member counts like one that mentions an app in the
  automatic-release check (`autonomy/decide.py:133`). Shadow and replay fake hand-offs.
- **Can ask list is the gate.** An employee can ask only agents on its list; the list is part of
  its plan and changes only through the owner (Studio or builder), never from a task.

### 4. The Can ask list

- New field on the employee's plan: `can_ask`, a list of the owner's agents (by id), at most 8
  (my call). Shown on the employee's Role/Setup like apps: "Can ask: Research agent, Writer
  employee". The owner adds or removes entries; removing an agent that's deleted happens by
  itself with a notice.
- Delegate's list is all the owner's active employees and deployed agents (not shared-in ones).
- Changing the list is a plan change: it gets a new version and the Level 8 release standard's
  "same reach" rule treats it as a reach change (owner approval, never an automatic release).
- The builder suggests the list when it builds or changes an employee, from the owner's
  existing agents that fit its role.

### 5. The builder plans and builds a team

A request for a team (several roles working together, one coordinating) no longer declines.
The builder answers with a **team plan**:

- **The lead:** an AI employee plan (role, apps, routines, approvals) plus its Can ask list.
  My call: a team always has a lead employee, and the team plan lives in the lead's builder
  project (an employee plan with a `team` section listing members); later changes ("add a
  fact-checker") go through that conversation. Delegate can still ask any agent without a team.
- **Members:** for each role, either **an existing agent** of the owner's that fits, reused as
  it is (named, with why it fits; my call: a team build never changes an existing agent; if one
  almost fits, the builder plans a new member or suggests changing it separately later), or
  **a new agent** with its own full plan, as the builder would plan it alone (chat, io or employee; decision 6).
- **How they work together:** in plain words, who asks whom for what, and what the lead checks
  before accepting.

The owner approves the team plan once (my call: one approval covers every member's plan,
shown in full; the owner can open and change any member's plan before approving). Then:

1. New members are built one after another, each in its own builder project (so each has its
   own conversation, versions, tests and Level 8 loop afterwards), with the build progress
   shown in the team conversation. A new chat or io member that fails its checks stops the
   team build with a plain message; members already built stay. (Employee members are
   activated, not built, so they have no build checks.)
2. The lead employee is activated last, with its Can ask list filled from the members.
3. Saved tests: each member gets its usual tests. The lead gets tests written by the builder
   at build time (as Level 8 already writes Hidden and Core tests), with hand-offs faked by
   written answers (like any tool in replay), plus at least one case where a member's answer is
   wrong and the lead must send it back or say so. Recorded answers from real runs join later.
   Real members are exercised by the hand-off evals, not by the lead's tests.

A team request needs app connections the same way a single employee does; the builder asks for
missing ones as today.

Deploying new chat/io/task members follows the normal deploy flow (owner's go). The lead can't
ask a member that isn't deployed yet; the team conversation says what still needs deploying.

### 6. Trace and Activity

- **One trace per root task:** a tree of who asked whom, each step's input summary, result
  status, cost and time, and any approvals waited on. Shown on the root task (Delegate thread,
  employee Work, outside task) and reachable from each member's run.
- **Each member's own Activity/Work** lists hand-off runs under "Asked by <caller>", like
  "From outside" today.
- **Usage** splits a root task's cost by member.

### 7. Level 8 and learning

- Every member keeps its own Level 8 loop and release standard, unchanged.
- **A send-back is feedback for the member:** the caller's reason is recorded on the member's
  run as a thumbs-down with a note, reaching its feedback inbox. My call: it is treated like
  end-user feedback, so changes driven by it always ask the owner (the existing Level 8 rule).
- The lead's own Level 8 loop covers its prompt and rules only; its Can ask list is reach and
  never changes by itself.
- A member's release or rollback doesn't need the lead's approval; the lead's saved tests use
  recorded answers, so they don't break when a member changes. (A weekly team check against
  live members is parked for later.)

### 8. Limits on what the owner sees and pays

- Cost of a chat or io member is measured best-effort: those agents take no per-call limit and
  the gateway meters them per agent, not per call, so their share is recorded after the call.
  My call: no template change in Level 9 (it would mean redeploying every member); a chat or io
  call is one short model turn, and each agent's own limits still apply.

- Hand-offs count toward the owner's daily cap (agents' share) like any agent spend.
- Hand-offs started by an outside caller (REST/MCP/A2A on an employee) stay inside that outside
  task's limits and the outside job caps; outside callers can't name a member directly.
- Helper-mode threads (collaborators) get no hand-off tools (non-goal above).

## Docs to change (first)

- `docs/agent-builder-capability-levels.md`: Level 9 entry rewritten to this scope (own agents,
  coordinator and members, Can ask, builder builds teams; outside A2A as a later add-on), status
  stays **Next** until built.
- Then, when built: `CLAUDE.md`, README, `builder/capabilities.py`, `later-levels.ts`,
  builder eval case `agent-team` (decline → team plan) and new eval cases for team requests.

## Evals and checks

- Builder evals: team requests plan a team (reusing an existing agent when one fits; building
  new ones otherwise); single-agent requests still plan one agent; outside-A2A and
  self-spawning requests still decline.
- Hand-off evals (real model calls, like the loop evals): a lead with two members gets a task
  done using both; a wrong member answer gets sent back; a cycle and a too-deep chain are
  refused; a budget runs out cleanly; a member's injected instruction in its reply is not
  followed.
- Service tests for every chain rule, permissions (no reach through a member), approvals in the
  chain, trace, budget split and the Can ask gate.

## Suggested order of plans (builder to confirm)

1. Hand-offs and chain rules: Delegate and employees ask employees and deployed agents; Can ask
   field; trace; budget; approvals with the chain.
2. The builder plans and builds teams; lead tests with faked hand-offs; builder evals.
3. Studio: Can ask editing, the team conversation, trace view, "Asked by" in Work/Activity,
   usage split; send-back feedback into Level 8.

## Left to the builder

- Exact table and column names; whether a hand-off to an employee reuses `EmployeeTask` or gets
  its own table.
- The internal route for calling deployed chat and io agents.
- Tool naming when many callees exist; summary length of inputs in the trace.
- Studio layout of the trace and Can ask editing (follow the redesign's look).
- Tuning the numbers marked "my call".
