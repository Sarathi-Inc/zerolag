# The "AI employees" page: lead with employees, show teams — design (small change)

Approved 2026-12-17.

## Why

The Agents page leads with the word "agents" and never mentions teams, so people don't see that
Zerolag's main product is AI employees, or that they can work together (Level 9: teams and
hand-offs). The owner wants AI employees highlighted and multi-agent work visible.

## Goal

Rename the page to "AI employees", show teams inside the list (a lead with its members nested
under it), and mention teams where people create things and on Home.

## Non-goals

- The landing page, agent workspaces (Test, Deploy, Activity, API docs), routes.
- Activity "Asked by" for deployed agents and a per-member usage split (left for later in the
  levels doc).

## Anti-goals

- Hiding an employee that is also a team member (it keeps its own row).
- Breaking existing links (`/agents`, `/agents/{id}`, `/agents/new` stay).

## Approaches

Naming: **A. rename to "AI employees" (chosen)** over B. keep "Agents" and add a Teams section.
Layout: **A. teams nested in the one list (chosen by the owner after mockups in Zerolag's look)**
over B. team cards with a who-asks-whom picture on top.

## Design

**Naming.** Sidebar item, page `<h1>`, ⌘K entry and the page's empty/error states say
"AI employees". Routes stay. `CLAUDE.md`'s naming rule changes: this page and the sidebar say
"AI employees"; inside an agent's workspace it stays "agent".

**Page (`/agents`).**
- Header: title `AI employees`; lede `They work for you inside Zerolag — alone, or as a team that
  hands work to each other.`; buttons `New team` (secondary) and `New AI employee` (primary).
- Filters: `All · Needs you · Working · Teams · Drafts` (`Teams` = leads and their members).
- Section `Your AI employees`:
  - A team lead (its plan has a team, or it has Can ask members — my call: a lead is an
    employee whose plan has `team`): indigo avatar, tag `Team · {n}`, members nested under it on an
    indigo connector, each `{name} · {agent|AI employee} · {deployed|not deployed|paused}`,
    linking to `/agents/{id}`.
  - An employee with Can ask members but no team: sub-line `Can ask {n} other(s)`.
  - An employee that is a member of a team: sub-line `Member of {lead name}` (it keeps its row).
- Section `Agents you've deployed` (muted): deployed chat/io agents with `member of {n} team(s)`
  where it applies. `In progress` and `Shared with me` unchanged.
- Visual: Studio tokens (off-white page, white 20px cards, near-black pill buttons, indigo
  `--primary` for team accents), per the approved mockup
  (`.superpowers/brainstorm/…/employees-design.html`, option A).

**Elsewhere.**
- New page (`/agents/new`): a third kind card `A team` — `A lead AI employee that hands parts of
  the work to others, reusing your agents and building the rest.` `New team` opens
  `/agents/new?prompt=Set up a team: ` (cursor at the end).
- Home "Your team" line counts teams: e.g. `4 AI employees · 1 team · 2 deployed agents`.

**API.** `GET /api/employees` adds per employee: `team: {members: [{project_id, name, kind,
ready}]} | null` (from the lead's active plan `team` + Can ask readiness) and `can_ask_count: int`.
Owner-scoped like today; one query set for the whole list (no request per employee).

## Left to the builder

Exact component split, connector styling, tests (vitest render tests for the roster grouping and
copy; a service test for the API fields), the Home line wording when there are no teams.
