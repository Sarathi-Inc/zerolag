# Level 10 — Organisations, departments and sharing: design

Status: Approved by the owner 2026-12-18. Points marked
*(builder's call)* were settled by Claude and are for the owner to check. Starts from the owner's decisions of 2026-12-17
in `docs/agent-builder-capability-levels.md` (Level 10) and the conversation of 2026-12-18.

## Intent

Zerolag today is one person's account. Level 10 makes it work for a company. **Each person
builds their own agents and AI employees, and shares the good ones.** Admins stay in the
background. Sharing is how good work spreads through the company.

Why: enterprise adoption. A company can only depend on Zerolag if its people can share what works,
without exposing anyone's private mail, memory or documents.

Success: Priya builds an inbox-triage AI employee and shares it with Sales. Rahul, in Sales, finds
it, connects his own Gmail, and it works on his inbox, with his memory and his approvals, at his
cost. When Rahul flags a bad answer, Priya sees the feedback (never his mail), releases a better
version, and everyone gets it.

## Goals

- Organisations with members, roles (admin, member) and departments. Every organisation has a
  default department that everyone belongs to.
- Sharing with a department or the whole organisation, for: agents, AI employees, skills, knowledge
  (wikis), memory facts and app connections.
- One access check everywhere an owner check is today, plus a test that fails when a route skips
  it.
- A company budget with each person's daily share.
- Existing users carry on unchanged, each as the admin of a one-person organisation.

## Non-goals (this design)

- **Dropping the package download** and moving deployed agents' end-user memory into Zerolag.
  This is a separate design, written after this one.
- **Encryption at rest** for memory and knowledge. Also a separate design.
- **Wikis filled automatically** from Gmail, Drive and other apps. That is long-term; this design
  only leaves room for it (see Knowledge).
- More than one organisation per person. The tables allow it later; the product shows one.
- Department admins. Departments are only for sharing for now.
- Personal settings layered on a shared AI employee. Memory covers small personal preferences;
  bigger changes use a copy.
- SSO (Keycloak and similar). Later.
- Firms publishing skills to the Zerolag library (the skills design's "later").

## Anti-goals: failure even if it works

- One person's private mail, memory, documents or app data reaching anyone else without that
  person's explicit, visible choice.
- A shared thing that acts in someone's name without being labelled with whose name.
- An admin who can read other people's private work. Admin means members and money, not data.
- A one-person account that notices any change except a new Organisation page.
- A missed access check that nobody notices (hence the route test).

## Constraints

- The hard rules in `CLAUDE.md` still apply: models only through the gateway, tool results are
  untrusted, and plain-sentence errors that never leak keys, URLs or headers.
- Ownership is `owner_id` in 32 tables and about 1,100 references in the code. The approach must
  ship in steps without a big-bang rewrite.
- The knowledge service (`services/knowledge/`) is a separate package with its own
  `account_id`. The knowledge graph (entities, facts) is merged per account across all of its
  documents.
- `users.is_admin` already means **Zerolag platform admin** (the `/admin` page). The organisation
  admin is a new, separate role. The two must never be confused in code or UI.
- Personal tokens (`zlp_`, `/v1`, `/mcp`) keep their own reach. A token can never reach more than
  its person can.

## Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Keep `owner_id` (it now means the creator). Add organisations, departments, members, and one `shares` table. One access check `can(person, action, thing)` replaces owner checks, and lists become "mine plus shared with me". A route test enforces the check. | Touches many files, but each change is small, and one-person accounts are untouched. It ships plan by plan. |
| B | Re-key every table to `org_id` plus `created_by` and rewrite every query. | Cleaner long term. But it's one huge, risky change to live data, and can't ship in steps. |
| C | Postgres row-level security enforces access in the database. | Strong guard against mistakes. But it fits badly with async SQLAlchemy, the separate knowledge and ontology services, and background workers, and it's hard to debug. It could be added later on top of A for the most sensitive tables. |

The owner picked A (2026-12-18).

## Decisions (owner, 2026-12-17 and 2026-12-18)

### Organisations and people

- A person belongs to one organisation. Signing up creates their organisation with them as its
  admin. An admin invites colleagues by email; an invited person joins that organisation instead of
  getting their own.
- Roles: **admin** (members, departments, budget) and **member**. An admin does not see or edit
  other people's private work.
- Departments are named groups of members, used only to share with. Everyone is in the default
  department. A company that has no departments never names one: "share with everyone" is the
  default department.
- Existing users: each becomes the admin of a one-person organisation. Everything they own stays
  private to them. Existing collaborator invites (`project_collaborators`) become co-editors of
  that agent (see Sharing).
- **Inviting someone who already has an account** (owner, 2026-12-18): they move into the
  inviting organisation with all their things, which stay private to them. Their old one-person
  organisation closes. If their old organisation has other members, the invite is refused with a
  plain sentence until they're the last member *(builder's call)*.

### Sharing: the general rule

- Everything is private by default.
- The owner can share a thing with a department or the whole organisation. A share is one of:
  - **use**: colleagues can find and use it;
  - **edit** (co-editors): named people who can change it.
- Only the owner and co-editors can change a shared thing. Only the owner can delete it or change
  who it's shared with.
- Withdrawing a share takes effect at once: new work is refused, and work already running or
  waiting for the people it reached stops, its approvals expired (changed 2026-12-19 in plan 2a's
  final review: a waiting job could otherwise be woken by a later answer). Leaving or being
  removed from the organisation does the same.
- Shared things show who owns them. Things used through a share are labelled with whose account
  they act in.

### Agents and AI employees

- **Use** (the common case): Rahul uses Priya's AI employee on *his* connections, with *his*
  memory, *his* approvals and *his* cost. He gets his own threads, routines and approval queue for
  it, kept by (employee, person). He receives every version Priya releases.
- **Feedback goes to the owner**: Rahul's ratings and corrections land in Priya's feedback inbox.
  She sees his comment and the step that went wrong, never his private data (mail bodies, his app
  results, his memory). The improver (Levels 7–8) proposes fixes; Priya releases them; everyone
  gets the better version. Level 8's automatic releases follow the owner's autonomy setting, as
  today.
- **Small personal preferences live in memory**: "sign off with Cheers, Rahul" is remembered for
  Rahul only (Level 6). Nothing new is built for this.
- **Copy** for real changes: Rahul can copy a shared agent or AI employee. The copy is his; it no
  longer gets Priya's updates, and his changes reach nobody else.
- **Co-editors** replace today's collaborator invites. A co-editor changes the agent through the
  builder like the owner. **A co-editor pays for their own builder turns from their own share**
  (owner, 2026-12-18). This replaces the per-agent helper allowance, and "co-editor" no longer
  means "acts in the owner's scope": routes that use `OwnerScope(owner)` for collaborators move to
  the access module.
- **Chat and io agents** *(builder's call)*: shared ones can be used in Zerolag (the Try page) and
  co-edited. Per-person memory and per-person cost on a deployed agent's address wait for the
  "drop the download" design, which moves end users' memory into Zerolag. Until then, a deployed
  agent's traffic counts against its owner, as today. "His memory, his cost" in Level 10 is for AI
  employees.
- **What a shared agent carries** *(builder's call)*: the agent's own knowledge base and its
  attached skills are usable *through the agent* by anyone the agent is shared with, but are not
  browsable by them. If the owner has attached their personal wiki, or a wiki narrower than the
  share's audience, the share dialog lists it and the owner confirms before sharing. Which apps the
  agent may use (`agent_app_permissions`) stays per agent. Autonomy and standing permissions
  ("always allow") are per (agent, person), because they concern that person's apps.
- **Teams (Level 9)** *(builder's call)*: sharing a lead AI employee lets colleagues use its
  members inside that team only, without sharing the members on their own.
- **Personal tokens** *(builder's call)*: a `zlp_` token reaches shared things at its person's level
  (use or edit), never more, and within its own reach. Outside addresses for AI employees (REST,
  MCP, A2A, use tokens) stay owner-only in Level 10. Tasks arriving there run as the owner.

### Skills

- Skills can be shared like agents (use or edit). Zerolag's starter skills stay available to
  everyone in every organisation.

### Knowledge: wikis at three levels

- Knowledge is a wiki at one of three levels: **yours**, **your department's**, or **the
  company's**. A department or company wiki belongs to that group, not to one person, so it stays
  when its starter leaves. Its creator is its first editor and can add editors; every member of the
  group can read it. A personal wiki can also be shared like anything else.
- Sources: uploads now. Later, sources fill wikis automatically from Gmail, Drive and other apps.
  **Rule fixed now for that later work:** an automatic source pulls from one person's own account,
  and only by their explicit choice per source. Connecting an app never fills a shared wiki on its
  own.
- Every search and every graph answer uses only the documents the reader may see. The graph is
  merged per account today, so a fact or entity is visible only if **at least one of its source
  documents** is visible to the reader. Facts never leak from a wiki the reader can't see.

### Memory

- Memory belongs to the person it is about. Nothing is shared automatically.
- A person can share a fact with their department or the organisation, only by confirming it
  themselves, and can unshare it at any time. Shared facts are read-only to others.
- An AI working for Rahul reads Rahul's memory plus facts shared with him, never another person's
  private memory. Builder Test chats read no personal memory (as decided in 2026-12-17).

### App connections

- Private by default. Sharing a connection is a deliberate step that names who it reaches and
  what they may do: **read only**, **draft**, or **act** (post, send, change).
- Example: the CEO shares their LinkedIn and X connection with the Social team, with "draft" or
  "act".
- **Who approves actions on a shared connection: the owner by default.** The CEO sees each post
  before it goes out. Optional: a **named approver** (for example, the head of Social) approves
  instead.
- Everything done through a shared connection is logged with who did it and in whose name. The
  owner can withdraw the share at any time. The secret never leaves the owner's connection.
- A shared AI employee used by Rahul uses Rahul's own connections by default. It uses a shared
  connection only if that connection was shared with Rahul, and the action then goes to that
  connection's approver.

### Budget

Owner, 2026-12-18:

- On hosted Zerolag, the **platform admin** (`/admin`) sets each organisation's daily total. The
  organisation admin divides it among people.
- Each person's share starts at today's default daily cap. The organisation admin can raise or
  lower one person's share. Adding a member doesn't shrink anyone's share.
- Both limits are enforced: a person stops at their share, and the organisation stops at its total,
  whichever comes first. Refusals are plain sentences that say which limit was reached.
- Usage counts against whoever ran it. For a shared AI employee, that's the person using it. A
  deployed agent's public traffic counts against its owner's agents' share, as today.
- Migration: an existing user's current daily and monthly caps become their one-person
  organisation's total and their own share.
- A personal token's cap stays inside its person's share.

### Admin page (organisation)

- Members (invite, remove, role), departments (create, rename, add or remove members), the budget
  and each person's share and spend. No view into anyone's private work.
- When a member leaves: their private things stay private and stop running. An admin can
  **transfer a leaver's shared agents, AI employees and skills** to another member, so things other
  people depend on keep working (owner, 2026-12-18). Department and company wikis already belong to
  the group.
- *(Builder's call)* An admin can withdraw any share made to a department or the whole
  organisation, and can name editors for a department or company wiki. Neither lets the admin open
  anyone's private work.

## How it fits together (Approach A)

- New tables: `organisations`, `org_members` (person, role), `departments`, `department_members`,
  `shares` (thing type, thing id, audience department or organisation or person, level use or edit,
  for connections the allowed actions and approver), and group ownership for wikis.
- One access module: `can(person, action, thing)` and `visible(person, thing_type)`. Today's
  `sharing/access.py` (`agent_access`) becomes a client of it.
- Per-person state for a shared AI employee (threads, routines, approval queue, memory, cost) is
  keyed by (employee, person). The owner's own use is the case where person equals owner.
- A test lists every Studio, `/v1` and `/mcp` route and fails if one reads or writes an owned
  thing without the access check (like the `/v1` default-deny test).
- The knowledge service gets the reader's visible documents with each search and filters chunks,
  entities and facts by source documents.

## Plans (about five, each shipped and deployed on its own)

1. Organisations, members, invites, the default department, moving existing users, the access
   module and the route test (no sharing visible yet).
2. Sharing agents, AI employees and skills: use, copy, co-editors (collaborators move over),
   per-person state, feedback to the owner.
3. Wikis at three levels and the filtered graph.
4. Memory sharing, and shared connections with allowed actions and approvers.
5. Budget with per-person shares, and the organisation admin page.

## Testing

- For every kind of thing: the owner can, a member with a share can (only what the share allows),
  a member without a share gets "not found", and someone in another organisation gets "not found".
- The route test: no route touches an owned thing without the access check.
- Rahul using Priya's AI employee: his connections, memory, approvals and cost; Priya's feedback
  inbox shows his comment without his data; Priya's release reaches him; his copy stops receiving
  her releases.
- Knowledge: a fact with sources in a visible and a hidden wiki is shown; a fact with only hidden
  sources is never shown, in search or in graph answers.
- Memory: a shared fact reaches colleagues only after the owner confirms it; unsharing removes it at
  once.
- Shared connection: an action waits for the owner, or the named approver; the log names both
  people; withdrawing the share refuses new actions.
- Migration: an existing user sees exactly what they saw before; existing collaborators become
  co-editors.
- Admin: an admin can't read a member's private agent, memory, wiki or connection.
- Builder evals and loop evals still pass (prompts change where shared skills, wikis and memory
  appear).

## Docs to change

- `docs/agent-builder-capability-levels.md` (Level 10: status, and the resolved open questions).
- `CLAUDE.md` Levels line, `docs/guide.md`, `README.md`.
- The agent collaborators design: a note that co-editors replace it.

## Left to the builder

Table and column names; the exact access-module API; how per-person state is keyed in each existing
table; the Studio layout of the shared section, the share dialog and the organisation page; how the
knowledge service receives the visible-document set; the order of work inside each plan.
