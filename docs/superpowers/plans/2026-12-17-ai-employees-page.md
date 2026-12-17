# The "AI employees" page — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename the Agents page to "AI employees", nest team members under their lead in the list, and mention teams on New and Home.

**Architecture:** One API addition (team members and Can ask count on `GET /api/employees`, team count on `GET /api/home`), then Studio: roster grouping in `lib/roster.ts`, rows in `components/studio/agent-row.tsx`, the page, sidebar/⌘K labels, the New page's third kind, Home's team line. Routes unchanged.

**Tech Stack:** FastAPI + SQLAlchemy (service), Next.js Studio (read `apps/studio/AGENTS.md`), vitest with `renderToStaticMarkup`, Node ≥ 20.19 (`/opt/homebrew/opt/node@24/bin`).

**Spec:** `docs/superpowers/specs/2026-12-17-ai-employees-page-design.md` (approved mockup: option A in `.superpowers/brainstorm/1509-1797522348/content/employees-design.html`).

## Global Constraints

- Routes stay: `/agents`, `/agents/{id}`, `/agents/new`.
- Copy (exact): title `AI employees`; lede `They work for you inside Zerolag — alone, or as a team that hands work to each other.`; buttons `New team` (secondary) and `New AI employee` (primary); filters `All · Needs you · Working · Teams · Drafts`; section `Your AI employees`; tag `Team · {n}`; member line `{name} · {agent|AI employee} · {deployed|not deployed|paused}`; sub-lines `Can ask {n} other` / `Can ask {n} others`, `Member of {lead name}`; section `Agents you've deployed`; deployed sub-line `member of {n} team` / `member of {n} teams`; New page kind title `A team`, body `A lead AI employee that hands parts of the work to others, reusing your agents and building the rest.`; New team link `/agents/new?prompt=` + encoded `Set up a team: `.
- A lead is an employee whose active plan has `team`. An employee member keeps its own row.
- Visual: Studio tokens only (indigo `primary` for team accents: lead avatar, tag, connector); follow the approved mockup option A.
- Naming rule: sidebar and this page say "AI employees"; an agent's own workspace keeps "agent". Update `CLAUDE.md` "Naming" accordingly.
- Plain sentences; Studio calls only relative `/api/*`; owner-scoped API; writes none.

## Review Focus

1. **A lead whose member was deleted** — the member is left out of the nested list, the tag counts only shown members; pinned in Task 1 (`test_team_skips_gone_members`) and Task 2.
2. **An employee that leads a team and is a member of another** — both sub-lines show (tag + `Member of …`); pinned in Task 2.
3. **Search and filters** — searching a member's name shows its lead with that member; `Teams` keeps leads (with members) and employees that are members; pinned in Task 2.
4. **Collaborator / shared agents** — "Shared with me" unchanged, no team data for shared projects; pinned in Task 3 (render test).
5. **Owner with no teams** — no `Teams` noise: tag and filter result empty state `No teams yet. Build one with New team.`; pinned in Task 2/3.

---

### Task 1: API — team members and Can ask count on employees; team count on Home

**Files:**
- Modify: `services/zerolag/zerolag/employees/routes.py` (`list_employees` ~:179), `services/zerolag/zerolag/home/routes.py` (`_team` ~:288)
- Test: `services/zerolag/tests/test_employees.py`, `services/zerolag/tests/test_home_routes.py`

**Interfaces:**
- Produces: each employee in `GET /api/employees` gains `team: {"members": [{"project_id", "name", "kind": "employee"|"agent", "ready": bool}]} | null` (members from the active plan's `team` resolved to project ids — draft keys via `teams.drafts.drafts_of`, agent ids as given — names/readiness via `handoffs.members.members_for(db, owner, lead_project_id)`; gone members left out) and `can_ask_count: int`. `GET /api/home` `team` gains `teams: int` (employees whose active plan has a team). Batched: a fixed number of queries for the whole list, not per employee.
- [ ] Tests: `test_employee_list_has_team_and_can_ask`, `test_team_skips_gone_members`, `test_plain_employee_has_no_team`, `test_home_counts_teams`. RED → implement → GREEN (`cd services/zerolag && env -u VIRTUAL_ENV uv run pytest tests/test_employees.py tests/test_home_routes.py -q`) → commit `feat(employees): the employee list says who is on each team`.

### Task 2: Roster grouping

**Files:**
- Modify: `apps/studio/lib/employees.ts` (`EmployeeSummary.team?`, `can_ask_count?`), `apps/studio/lib/roster.ts`, `apps/studio/lib/home.ts` (`Home["team"].teams?`, `teamLine`)
- Test: `apps/studio/tests/roster.test.ts`, `apps/studio/tests/home.test.ts`

**Interfaces:**
- Produces: `ROSTER_FILTERS = ["All", "Needs you", "Working", "Teams", "Drafts"]`; `EmployeeRow` gains `members: TeamMember[]` (from `employee.team`), `memberOf: string[]` (lead names), `canAsk: number`; `Roster.deployed` items carry `teams: number` (count of leads listing them) via a parallel map `deployedTeams: Record<string, number>`; `filterRoster(roster, "Teams", q)` keeps leads and employees with `memberOf.length`; search matches a member name on its lead row; pure helpers `teamTag(n)`, `memberLine(m)`, `canAskLine(n)`, `memberOfLine(names)`, `deployedTeamsLine(n)` returning the exact copy. `teamLine` adds `{n} team(s)` after AI employees: e.g. `4 AI employees · 1 team · …`.
- [ ] Tests for every helper's copy (singular/plural), grouping, filters, search, a member of a team that also leads one (Review Focus 2), gone members. RED → implement → GREEN (`export PATH=/opt/homebrew/opt/node@24/bin:$PATH; cd apps/studio; npx vitest run tests/roster.test.ts tests/home.test.ts`) → commit `feat(studio): the roster knows teams`.

### Task 3: The page, rows, sidebar and ⌘K

**Files:**
- Modify: `apps/studio/app/(studio)/agents/page.tsx`, `apps/studio/components/studio/agent-row.tsx` (`EmployeeRosterRow`: lead avatar, tag, nested members with connector; `DeployedRosterRow`: teams sub-line), `apps/studio/components/studio/sidebar.tsx:270` (label `AI employees`), `apps/studio/lib/palette.ts:25` (label `AI employees`), `CLAUDE.md` (Naming)
- Test: `apps/studio/tests/agents-page.test.tsx` (new), `apps/studio/tests/palette.test.ts`

**Interfaces:**
- Consumes: Task 2 helpers.
- Produces: the header, buttons, sections and copy from Global Constraints; empty state for `Teams` filter `No teams yet. Build one with New team.`; members are links to `/agents/{project_id}`.
- [ ] Render tests: title/lede/buttons; a lead with two nested members and the tag; `Agents you've deployed` with `member of 1 team`; shared section unchanged; palette label. RED → implement → GREEN → `scripts/check ui` → commit `feat(studio): AI employees lead the page, with teams shown together`.

### Task 4: New page and Home

**Files:**
- Modify: `apps/studio/lib/new-agent.ts` (`KINDS` third entry, `newTeamHref()`), `apps/studio/app/(studio)/agents/new/page.tsx` (grid fits three kinds; `?prompt=` already pre-fills), `apps/studio/components/studio/home/team-line.tsx` only if layout needs it
- Test: `apps/studio/tests/new-agent.test.ts`, `apps/studio/tests/home.test.ts`

**Interfaces:**
- Produces: `KINDS[2] = {icon: Users, title: "A team", body: …exact copy}`; `newTeamHref = () => newAgentHref("Set up a team: ")` — note `newAgentHref` trims, so build the href directly: `/agents/new?prompt=${encodeURIComponent("Set up a team: ")}` and the page puts the cursor at the end.
- [ ] Tests for the kind copy and the href. RED → implement → GREEN → `scripts/check` (py and ui) → commit `feat(studio): teams on the New page and Home`.
