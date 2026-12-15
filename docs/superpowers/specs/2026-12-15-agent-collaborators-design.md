# Agent collaborators: invite someone to help fix one agent

Date: 2026-12-15. Status: draft for the owner's approval.

## Why

Someone building an agent or AI employee gets stuck. They want a person who already uses
Zerolag to step in and improve that one agent, quickly. They send a link; the helper clicks it
and can work on the agent from their own Zerolag.

## Goals

- The owner of an agent or AI employee creates an **invite link** for that one agent.
- A signed-in Zerolag user who opens the link becomes a **collaborator** on that agent.
- The collaborator sees it under **Shared with me** in their Agents list and can work on it:
  builder chat, plan changes, builds, tests and saved tests, versions, activity, feedback and
  improvements.
- **The owner pays for everything** on that agent, including the collaborator's builder chat
  (owner's decision 2026-12-15: the collaborator is there to help the owner fix things fast).
- The owner sees who has access and can remove a collaborator or cancel a link at any time.

## Non-goals

- Teams, workspaces, organisations or roles (later; see the enterprise direction notes).
- Inviting people who have no account. The link needs a signed-in user; an uninvited person
  still goes through the Admin invite list first.
- Email delivery of the link (no mail server on the hosted install). The owner copies it.
- Real-time co-editing. One builder turn at a time per agent (already enforced).
- Sharing Delegate, memory pages, knowledge bases, connected apps or tokens.

## Anti-goals

- A collaborator reaching anything of the owner's beyond that one agent.
- A collaborator spending the owner's money on things that aren't that agent.
- A forwarded link letting a stranger in silently.
- A collaborator seeing or changing the owner's connected app accounts (Gmail etc.).

## Approaches (owner picked A)

- **A. Share one agent (chosen).** A table records "this user can help with this agent".
  Agent routes accept the owner or a collaborator and then act as the owner for that agent,
  so costs land on the owner automatically. Owner-only actions stay owner-only.
- B. Teams first, sharing as a small team: the long-term shape, several times the work.
- C. A link that logs the helper into the owner's account limited to one agent: least code,
  but the helper acts as the owner and one missed check exposes everything.

## How it works today (relevant parts)

- Every row is owned by one user (`owner_id`); user-facing code reads through `OwnerScope`
  (`zerolag/scoped.py`), built from the signed-in user by `owner_scope`.
- Agent workspace routes live under `/api/projects/{project_id}/…` in builder, generate,
  runtime (preview, deploy, activity), versions, feedback, improve, autonomy, knowledge agent
  routes, and `/api/employees/{employee_id}/…` for AI employees.
- The builder already refuses a second concurrent turn on a project with 409 and a sentence.
- Costs are recorded against the token's `owner_id`; builder turns against the project owner.

## Design

### Data (one migration)

- `project_collaborators`: `project_id` (FK, cascade), `user_id` (FK users, cascade),
  `added_by`, `created_at`; unique (`project_id`, `user_id`).
- `project_invite_links`: `id`, `project_id` (FK, cascade), `token_hash` (sha256 of a random
  token, like login sessions), `created_by`, `created_at`, `expires_at` (7 days),
  `used_by` / `used_at` (null until accepted), `revoked_at`.

### Access rule

A new dependency, e.g. `project_access(project_id) -> ProjectAccess(scope, role)`:
- owner → `OwnerScope(db, owner_id)`, role `owner`;
- collaborator (row in `project_collaborators`, owner account not disabled) →
  `OwnerScope(db, project.owner_id)`, role `collaborator`;
- anyone else → 404 (same as today, nothing reveals the agent exists).

Agent routes switch from `owner_scope` to `project_access` and use its scope, so every read,
write and cost stays the owner's. Routes not about one agent keep `owner_scope`.

**Owner-only** (collaborator gets 403 "Only the agent's owner can do that."): deploy,
undeploy, deployment webhook secret, delete, autonomy settings, rollback/revert to a version,
approving improvements that would go live, sharing (links and collaborators), agent connected
apps and app permissions, package download.

**Collaborator allowed**: read the agent and its plan; builder chat; approve plan and build;
preview/test runs and conversations; saved tests and runs; versions list; activity and usage;
feedback inbox actions; improvements view, retry, discard. (Exact per-route table is part of
the plan.)

### Invite links

- Owner: "Share" in the agent header → "Create invite link" → copy
  `https://<studio>/invite/<token>`. Shows existing collaborators and open links with Remove /
  Cancel.
- A link works **once**, expires after **7 days**, and can be cancelled.
- Opening the link: not signed in → sign in, then back to the link. Signed in → "Join
  <agent name> as a collaborator?" with the owner's email; Accept adds the row and opens the
  agent. The owner opening their own link, an expired, used or cancelled link → a plain
  sentence ("This invite link has expired." etc.).
- Up to 10 collaborators per agent (my call: keeps it a helping feature, not a team).

### What the owner and collaborator see

- Collaborator's Agents list: a **Shared with me** section with the agent and its owner.
- Agent header: a small "Shared by <owner email>" for the collaborator; a "Share" button for
  the owner; owner-only buttons hidden for the collaborator.
- Builder chat is one conversation per agent; messages show who wrote them (owner/helper).
- If the owner is disabled or deletes the agent, collaborators lose access with it.

### Calls settled after the builder check (*my calls*)

- **Approvals, routines and pausing on an AI employee are owner-only**: approving a pending
  action, creating/editing/enabling routines, run now, pause/resume. A routine runs on the
  owner's apps unattended, which is deploy-level power.
- **Fail closed**: every agent route is converted one by one with a test; a route not yet
  converted keeps `owner_scope`, so a collaborator gets 404 there, never more access.
- **The owner sees everything the collaborator does** on the agent (test conversations,
  activity, feedback actions); there is no agent transfer, so nothing to inherit.
- **Agent-attached knowledge** (documents attached to this agent) counts as part of the agent:
  a collaborator can list and search it. The owner's other knowledge bases stay private, and
  attaching or detaching knowledge is owner-only.

### Owner's decisions after the builder check (2026-12-15)

**AI employees: restricted helper mode.** A collaborator may work on an AI employee, but:
- The collaborator's test chats with the employee are their **own conversation** (a separate
  thread owned by the owner's account, marked as a helper thread, visible to both), never the
  owner's thread.
- In a helper thread the employee **recalls none of the owner's memories** and **writes
  nothing to memory or the history index**.
- Any tool call that would act on the owner's connected apps (read or write) is **held for the
  owner's approval** through the existing approvals flow; the collaborator sees "Waiting for
  the owner to approve." Built-in tools that touch no owner account (e.g. web search) run.
- The collaborator can still change the employee's instructions, plan, tools and saved tests,
  and run them (saved-test runs follow the same rules: no memory, app actions held).

**Helper allowance.** Each shared agent has a daily helper allowance, **$5.00 by default**,
editable by the owner in the Share dialog (0–1000, blank = default). Everything a collaborator
causes on that agent (builder turns, test runs, helper threads) counts toward it, and toward
the owner's own daily and monthly limits as usual. When it is used up, the collaborator gets:
"This agent's helper allowance for today is used up. It renews at 00:00 UTC on 16 Dec (in …)."
The owner is not affected. The Share dialog shows helpers' spend today.

This needs spend to record who caused it (the acting user) alongside `owner_id`.

## Left to the builder

- The exact per-route owner/collaborator table, keeping the lists above.
- Studio layout of the Share dialog and Shared with me section.
- How builder messages record their author.
