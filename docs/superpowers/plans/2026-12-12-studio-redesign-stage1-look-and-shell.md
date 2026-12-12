# Studio redesign, stage 1: look and shell — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The whole Studio takes the landing page's look, gets the new sidebar and ⌘K palette, and Home becomes a read-only briefing fed by a new `GET /api/home`.

**Architecture:** Re-point the existing design tokens in `app/globals.css` and swap Geist for the landing's bundled fonts, so every existing component re-skins without edits. Rebuild the sidebar, drop the header bar's notifications, and add a command palette. Add one read-only API route that aggregates what Home shows; Home renders it and links every row to its home page.

**Tech Stack:** Next.js 16 / React 19 / Tailwind 4 (`apps/studio`, read `apps/studio/AGENTS.md` first), vitest, Playwright + axe; FastAPI / SQLAlchemy async / pytest (`services/zerolag`).

**Spec:** `docs/superpowers/specs/2026-12-12-studio-redesign-design.md` (stage 1 of 4). Visual reference: `docs/superpowers/specs/assets/2026-12-12-studio-redesign-prototype.html` — open it in a browser; its CSS custom properties at the top are the palette, and the `#home`, `#sign-in`, `#sign-up` screens and the sidebar are what this stage ports.

## Global Constraints

- "Zerolag" in user-facing text; entry screens (sign-in, sign-up, Home) say "AI employees"; the Agents list and agent workspace say "agent".
- Stage 1 does not rename the Assistant: its sidebar item stays "Assistant" → `/assistant` (stage 2 renames it to Delegate).
- No example data from the prototype ("Northwind", "Acme", the four employees) in product code or tests' expected copy.
- Fonts: the three OFL files already vendored in `components/landing/fonts/` via `components/landing/fonts.ts`; no font service at build or run time. Remove the `geist` dependency.
- Light and dark via `next-themes` (`.dark` on `<html>`); phone width (390px) has no horizontal scroll; no serious or critical axe violations in either theme.
- Errors shown to people are plain sentences; nothing on Home approves, reconnects or decides — every row links to its home.
- `GET /api/home` is session-only and scoped to the signed-in owner; writes nothing.
- Checks: `scripts/check ui` and `scripts/check py` pass at the end; Studio e2e (`npm run e2e` in `apps/studio`, Docker stack up) passes.

## Review Focus

1. A brand-new account (no agents, approvals, memories, connections): Home reads "You're all caught up." with an empty-state feed and a team line that invites creating an agent, not zeros everywhere — Task 2 and Task 4 tests.
2. Another account's data never shows on Home (approvals, jobs, memories of a second user) — Task 2 test `test_home_is_owner_scoped`.
3. The person's time zone is unset or invalid: "this week" and "since yesterday" fall back to UTC instead of erroring — Task 2 test `test_week_bounds_fall_back_to_utc`.
4. Old links (`/templates`, `/integrations`, `/home?prompt=…` from onboarding) still land somewhere useful — Task 6 e2e.
5. Dark theme contrast on the new tokens (muted text, chips, deep-ink card) passes axe — Task 1 and Task 7 e2e.

---

## File map

| File | Responsibility |
|---|---|
| `apps/studio/app/globals.css` | Token values (light/dark), new tokens, font and radius theme entries |
| `apps/studio/app/layout.tsx` | Root fonts (landing fonts instead of Geist), metadata description |
| `services/zerolag/zerolag/home/__init__.py`, `home/routes.py` | `GET /api/home` |
| `services/zerolag/zerolag/app.py` | Register the home router |
| `services/zerolag/tests/test_home_routes.py` | API tests |
| `apps/studio/lib/home.ts` | Types, `getHome()`, pure formatters |
| `apps/studio/tests/home.test.ts` | Formatter tests |
| `apps/studio/app/(studio)/home/page.tsx` | Home briefing (rewritten) |
| `apps/studio/components/studio/home/*.tsx` | `NeedsYou`, `TeamLine`, `WeekCard`, `SinceYesterday` |
| `apps/studio/components/studio/sidebar.tsx`, `nav-item.tsx`, `app-shell.tsx` | New sidebar, footer, drawer |
| `apps/studio/components/studio/spend-meter.tsx` | Today's spend meter |
| `apps/studio/components/studio/command-palette.tsx` | ⌘K palette |
| `apps/studio/next.config.ts` | Redirects |
| `apps/studio/app/(auth)/sign-in/page.tsx`, `sign-up/page.tsx`, `components/studio/auth-art.tsx` | Split-screen auth |
| e2e: `shell.spec.ts`, `home.spec.ts`, `global-pages.spec.ts`, `auth.spec.ts`, new `look.spec.ts` | Rewritten with the screens they test |

---

### Task 1: Tokens and fonts

**Files:**
- Modify: `apps/studio/app/globals.css`, `apps/studio/app/layout.tsx`, `apps/studio/package.json` (drop `geist`)
- Test: `apps/studio/e2e/look.spec.ts` (new)

**Interfaces:**
- Produces: CSS tokens every later task uses — existing names re-pointed, plus new `--ink-3`, `--deep`, `--deep-fg`, `--deep-muted`, `--deep-line`, `--deep-accent`, `--deep-ok`, `--saffron`, `--check`, and Tailwind colours `deep`, `deep-fg`, `deep-muted`, `deep-line`, `deep-accent`, `deep-ok`, `saffron`, `ink-3`; `--font-sans` (Manrope), `--font-serif` (Libre Baskerville italic), `--font-mono` (JetBrains Mono).

- [ ] **Step 1: Write the failing e2e test** `look.spec.ts`:
  - `test("paper and ink, light")`: on `/home` with `colorScheme: "light"`, `getComputedStyle(document.body).backgroundColor === "rgb(252, 252, 252)"` and `.color === "rgb(17, 17, 18)"`.
  - `test("paper and ink, dark")`: same with dark → `rgb(23, 23, 26)` and `rgb(243, 243, 244)`.
  - `test("type is the landing's")`: `getComputedStyle(document.body).fontFamily` does not contain `Geist`, and an `<em>` inside the Home `h1` has `font-style: italic`.
- [ ] **Step 2: Run** `cd apps/studio && npx playwright test e2e/look.spec.ts` — Expected: FAIL (old colours, Geist).
- [ ] **Step 3: Re-point the tokens** in `globals.css`. Light / dark values (from the prototype's `:root` and dark blocks):

  | token | light | dark |
  |---|---|---|
  | `--background` | `#fcfcfc` | `#17171a` |
  | `--surface` | `#ffffff` | `#1d1d20` |
  | `--surface-muted` | `#f3f4f5` | `#202024` |
  | `--border` | `#e7e8ea` | `#2c2d31` |
  | `--text` | `#111112` | `#f3f3f4` |
  | `--muted` | `#55575b` | `#b0b3b8` |
  | `--ink-3` | `#6c6f74` | `#8f9297` |
  | `--primary` | `#3b30e6` | `#a8a3ff` |
  | `--primary-soft` | `#eeedff` | `#25234b` |
  | `--primary-solid` | `#111112` | `#f3f3f4` |
  | `--primary-foreground` | `#fcfcfc` | `#111112` |
  | `--success` | `#097a5d` | `#45d1a8` |
  | `--warning` | `#a35400` | `#ffb15c` |
  | `--danger` | `#b42318` | `#ff9a8f` |
  | `--input` | `#6c6f74` | `#8f9297` |
  | `--deep` / `--deep-fg` / `--deep-muted` | `#0e1630` / `#f3f3ff` / `#b9bed6` | `#0b1126` / same / same |
  | `--deep-line` / `--deep-accent` / `--deep-ok` | `#263060` / `#9c96ff` / `#45d1a8` | `#232c58` / same / same |
  | `--saffron` / `--check` | `#ff8a00` / `#0fa37f` | same / `#2fd3a2` |

  `--primary-solid-hover`: `color-mix(in srgb, var(--primary-solid) 86%, var(--background))`. Shadow: `--shadow-float-value: 0 1px 2px rgb(17 17 18 / .04), 0 24px 56px -28px rgb(17 17 18 / .22)` (dark: `0 1px 2px rgb(0 0 0 / .4), 0 24px 56px -28px rgb(0 0 0 / .8)`). Radii: `--radius-card: 20px; --radius-input: 14px; --radius-button: 999px`. Fonts in `@theme inline`: `--font-sans: var(--font-zl-sans), ui-sans-serif, system-ui, sans-serif`, `--font-serif: var(--font-zl-serif), Georgia, serif`, `--font-mono: var(--font-zl-mono), ui-monospace, monospace`; `body` uses `var(--font-sans)`. Add a base rule `h1 em, h2 em { font-family: var(--font-serif); font-style: italic; font-weight: 400; letter-spacing: -0.02em; color: var(--primary); }`.
- [ ] **Step 4: Swap fonts** in `app/layout.tsx`: put `landingFontVariables` (from `components/landing/fonts.ts`) on `<html>` instead of the Geist variables; set the metadata description to "Hand work to AI employees you can depend on." Remove `geist` from `package.json` and run `npm install`. Grep `font-geist` across `apps/studio` and replace any use with the theme fonts.
- [ ] **Step 5: Run** `npx playwright test e2e/look.spec.ts` — Expected: PASS. Run `npm run typecheck && npm run lint && npm test` — Expected: PASS.
- [ ] **Step 6: Commit** `feat(studio): the landing page's palette and type across the Studio`.

### Task 2: `GET /api/home`

**Files:**
- Create: `services/zerolag/zerolag/home/__init__.py`, `services/zerolag/zerolag/home/routes.py`
- Modify: `services/zerolag/zerolag/app.py` (include the router next to `usage_router`)
- Test: `services/zerolag/tests/test_home_routes.py`

**Interfaces:**
- Produces: `GET /api/home` → 200 JSON (session only, `Depends(current_user)` like `usage/routes.py`):

```json
{
  "needs": [{"kind": "approvals", "count": 2, "agent_id": null, "agent_name": null},
            {"kind": "proposal", "count": 1, "agent_id": "prj_…", "agent_name": "…", "passed": 18, "total": 18},
            {"kind": "connection", "count": 1, "app": "gmail", "label": "…"},
            {"kind": "memories", "count": 2},
            {"kind": "stopped", "count": 1, "agent_id": "prj_…", "agent_name": "…"}],
  "team": {"employees": 4, "working": 1, "paused": 0, "needs_you": 2, "deployed": 2},
  "week": {"since": "2026-12-07T00:00:00Z", "jobs_done": 186, "tests_passed": 123, "tests_total": 126,
           "versions_approved": 2, "reverts": 0},
  "feed": [{"at": "…", "kind": "job_done", "agent_id": "prj_…", "agent_name": "…"}]
}
```

  `needs` order: approvals, proposal (one per project), connection (one per connection), memories, stopped (one per employee). Feed kinds: `job_done`, `job_error`, `proposal`, `version`, `revert`, `approval_approved`, `approval_rejected`.

- [ ] **Step 1: Write failing tests** in `test_home_routes.py` (sign up with the `_user` pattern from `tests/test_approvals_routes.py`; insert rows directly with the `kdb`/session fixtures as those tests do):
  - `test_new_account_is_calm`: `needs == []`, `feed == []`, `team == {"employees": 0, "working": 0, "paused": 0, "needs_you": 0, "deployed": 0}`, `week["jobs_done"] == 0`.
  - `test_needs_lists_each_kind`: 2 pending approvals (one expired-status row is not counted), an `Improvement(status="review", candidate_passed=18, candidate_total=18)`, a `Connection(status="expired", app="gmail")`, 2 `Memory(status="waiting")`, and an employee whose latest `AssistantJob` has `status="error"` → `[n["kind"] for n in needs] == ["approvals", "proposal", "connection", "memories", "stopped"]`, counts 2/1/1/2/1, proposal `passed == 18`.
  - `test_team_counts`: 2 employees (one `paused`, one with a running job), one project with `AgentRuntime(deployed_status="running")` → `{"employees": 2, "working": 1, "paused": 1, "deployed": 1, …}`.
  - `test_week_counts`: jobs `done` with `ended_at` this week and last week → only this week's counted; latest `CaseRun(status="done")` per project summed (two runs on one project: only the newer counts); `AgentChange(kind="version")` and `(kind="revert")` this week → `versions_approved`, `reverts`.
  - `test_feed_since_yesterday_newest_first`: events today, yesterday and three days ago → only today's and yesterday's, newest first, capped at 20.
  - `test_home_is_owner_scoped`: a second user's approvals, memories and jobs don't appear in the first user's response.
  - `test_week_bounds_fall_back_to_utc`: `User.timezone = "Not/AZone"` → 200, `week["since"]` is Monday 00:00 UTC.
  - `test_needs_session`: a request with a `zlm_` bearer token → 403 (follow `assistant/routes.py` `session_only`).
- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_home_routes.py -q` — Expected: FAIL (404).
- [ ] **Step 3: Implement** `routes.py` with `router = APIRouter(prefix="/api/home", tags=["home"], dependencies=[Depends(session_only)])` and `async def home(db: Db, owner: Owner) -> dict[str, Any]`. Helpers, one query each: `_needs(db, owner)`, `_team(db, owner)`, `_week(db, owner, since: datetime)`, `_feed(db, owner, since: datetime)`, and `_bounds(tz_name: str | None, now: datetime) -> tuple[datetime, datetime]` returning (start of this week Monday 00:00, start of yesterday 00:00) in the person's zone, UTC on a missing or unknown zone (`zoneinfo.ZoneInfo`, catch `ZoneInfoNotFoundError` and `ValueError`). Agent names come from `Project.title`. "Working" reuses `employees.routes._busy_agents`. Stopped = employees whose most recent job (by `created_at`) has `status == "error"`.
- [ ] **Step 4: Run** the tests — Expected: PASS. Run `scripts/check py` from the repo root — Expected: PASS (ruff, format, all service tests).
- [ ] **Step 5: Commit** `feat(home): GET /api/home, the briefing's needs, team, week and feed`.

### Task 3: `lib/home.ts`

**Files:**
- Create: `apps/studio/lib/home.ts`
- Test: `apps/studio/tests/home.test.ts`

**Interfaces:**
- Consumes: `GET /api/home` (Task 2).
- Produces: types `Home`, `Need`, `FeedItem`; `getHome(): Promise<Home>` (via `api` from `lib/api.ts`); `greeting(hour: number): "Good morning." | "Good afternoon." | "Good evening."`; `needsHeadline(n: number): string`; `needLink(need: Need): { title: string; detail: string; href: string; cta: string }`; `teamLine(team: Home["team"]): string`; `feedText(item: FeedItem): string`; `feedHref(item: FeedItem): string`.

- [ ] **Step 1: Write failing tests** in `home.test.ts`:
  - `greeting(9)` → `"Good morning."`, `greeting(14)` → `"Good afternoon."`, `greeting(19)` → `"Good evening."`, `greeting(4)` → `"Good evening."`.
  - `needsHeadline(0)` → `"You're all caught up."`; `needsHeadline(1)` → `"One thing needs you."`; `needsHeadline(3)` → `"Three things need you."`; `needsHeadline(12)` → `"12 things need you."`.
  - `needLink({kind:"approvals",count:2})` → title `"2 approvals waiting"`, href `"/approvals"`, cta `"Review"`; `count:1` → `"1 approval waiting"`.
  - `needLink({kind:"proposal",count:1,agent_id:"prj_a",agent_name:"Support",passed:18,total:18})` → title `"Support has an improvement ready"`, detail `"Passes 18 of 18 saved tests."`, href `"/agents/prj_a/changes"`, cta `"Review"`.
  - `needLink({kind:"connection",count:1,app:"gmail",label:"work"})` → title `"Gmail needs signing in again"`, href `"/integrations"`, cta `"Open Connections"` (stage 1 route; Task 6 changes the href to `/connections` and updates this test).
  - `needLink({kind:"memories",count:2})` → title `"2 new memories to check"`, href `"/memory"`, cta `"Open Memory"`.
  - `needLink({kind:"stopped",count:1,agent_id:"prj_b",agent_name:"Invoices"})` → title `"Invoices stopped"`, href `"/agents/prj_b"`, cta `"Open"`.
  - `teamLine({employees:0,working:0,paused:0,needs_you:0,deployed:0})` → `"No agents yet."`; `teamLine({employees:4,working:1,paused:0,needs_you:2,deployed:2})` → `"4 AI employees · 1 working · 2 need you · and 2 deployed agents"` (zero parts omitted; singular "needs you" for 1).
  - `feedText({kind:"job_done",agent_name:"Support"})` → `"Support finished a job."`; `revert` → `"Support went back to an earlier version."`; `approval_approved` → `"You approved Support's request."`; `feedHref` for an `agent_id` → `/agents/<id>`, approvals → `/approvals`.
- [ ] **Step 2: Run** `npx vitest run tests/home.test.ts` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `lib/home.ts`; app names via `appName` from `lib/approvals.ts`; number words one–nine for the headline, digits from 10.
- [ ] **Step 4: Run** the test — Expected: PASS.
- [ ] **Step 5: Commit** `feat(studio): Home's data and wording`.

### Task 4: Home as a briefing

**Files:**
- Modify: `apps/studio/app/(studio)/home/page.tsx` (rewrite)
- Create: `apps/studio/components/studio/home/needs-you.tsx`, `team-line.tsx`, `week-card.tsx`, `since-yesterday.tsx`
- Delete: Home-only components the old page used (the two composers' Home wrappers, `LineMotif`, Home template grid) once nothing imports them — grep before deleting.
- Test: `apps/studio/e2e/home.spec.ts` (rewrite)

**Interfaces:**
- Consumes: `getHome`, formatters (Task 3); `startDraft` (existing, used by the old Home).

Layout (prototype `#home`): eyebrow with the weekday and date in mono; `h1` = `greeting(hour)` + headline with the count words in `<em>`; lede; one button "Hand something over" → `/assistant` (stage 2 retargets it). Two columns ≥1120px (`minmax(0,1fr) 340px`), one below: left "Needs you" (card of rows: tinted icon, title, detail, a link styled as a button) and "Your team" (one card link to `/agents` with `teamLine`); right the deep-ink "This week" card (`bg-deep text-deep-fg`, big `jobs_done` in mono, rows for tests passing, versions approved, reverts) and "Since yesterday" (a timeline list).

`/home?prompt=…` keeps working for onboarding: when `prompt` is present, call `startDraft(prompt)` and `router.replace` to `/agents/new/<id>`, rendering nothing else.

- [ ] **Step 1: Rewrite** `home.spec.ts`:
  - `test("a new account is all caught up")`: h1 contains "You're all caught up."; no "Needs you" rows (`getByRole("list", {name: "Needs you"})` has 0 items); team card text "No agents yet."; "Since yesterday" shows "Nothing yet. What your team does shows up here."; link "Hand something over" has href `/assistant`.
  - `test("a waiting approval links to Approvals")`: create a pending approval through the API helper used in `e2e/` (or the fake provider route the approvals specs use); reload; row "1 approval waiting" with link "Review" → `/approvals`; sidebar Approvals count shows 1.
  - `test("onboarding's prompt still starts an agent")`: goto `/home?prompt=Build%20a%20ticket%20classifier` → URL matches `/agents/new/prj_`, conversation contains the text.
  - `test("home has no serious a11y violations")` in light and dark with `expectNoA11yViolations`.
- [ ] **Step 2: Run** `npx playwright test e2e/home.spec.ts` — Expected: FAIL.
- [ ] **Step 3: Implement** the page and four components. Data loads client-side with `getHome()`; while loading show skeletons (`components/ui/skeleton.tsx`); on error a plain sentence "Home couldn't load. Try again." with a retry button.
- [ ] **Step 4: Run** the spec — Expected: PASS. Run `npm run typecheck && npm run lint && npm test`.
- [ ] **Step 5: Commit** `feat(studio): Home is a briefing; every row links to its home`.

### Task 5: Sidebar, drawer and footer

**Files:**
- Modify: `apps/studio/components/studio/sidebar.tsx`, `nav-item.tsx`, `app-shell.tsx`, `user-menu.tsx`
- Create: `apps/studio/components/studio/spend-meter.tsx`
- Delete: `apps/studio/components/studio/notifications.tsx` and `listNotifications` in `lib/data/usage.ts` (and its tests)
- Test: `apps/studio/e2e/shell.spec.ts` (rewrite)

**Interfaces:**
- Produces: `SpendMeter()` reading `GET /api/usage/today` (existing; returns today's spend and cap — read its shape in `usage/routes.py`); sidebar order used by later stages.

Sidebar (prototype sidebar): logo · workspace switcher (unchanged) · a "Search or hand over ⌘K" button that opens the palette (Task 7; until then it does nothing visible — wire it in Task 7) · nav "Main": Home (badge = count of `needs` from `getHome`, refreshed every 30 s), Assistant, Approvals (existing pending badge), Agents · heading "Library" · Knowledge, Memory (existing waiting badge), Connections (`/integrations` in this task) · footer: `SpendMeter` (link to `/usage`, "Today's model spend $x / $cap", a bar using `--success`, amber `--warning` above 80 %), the person (avatar initials + email, link to `/settings`) with a theme switch button (light ↔ dark, label "Switch to dark theme"/"Switch to light theme"), and "A Chittansh AI project" linking to `https://chittansh.com` (`CHITTANSH_URL` from `components/landing/links.tsx`) with the Chittansh mark (`components/landing/chittansh-mark.tsx`). Removed: "New agent", the employee sub-list (`EmployeeNavList`, `useEmployees`), Browser, Templates, Usage and Settings nav items, the divider. Active item: surface background with a hairline ring (prototype `.nav a[aria-current]`). Keep collapse to 68px (icons only, badges become dots). The header bar shows only below `md` (menu button + logo); the notifications bell goes. Theme options leave the user menu (the switch replaces them).

- [ ] **Step 1: Rewrite** `shell.spec.ts`:
  - `test("sidebar order")` (desktop): `nav "Main"` links have text `["Home", "Assistant", "Approvals", "Agents", "Knowledge", "Memory", "Connections"]` (badge digits excluded via `getByRole("link", {name})` per item, or assert with `toHaveText` on the label spans).
  - `test("active item")`: on `/approvals`, "Approvals" has `aria-current="page"`, "Agents" doesn't; on `/agents/new`, "Agents" is current.
  - `test("collapse persists")`: as today (240px ↔ 68px).
  - `test("spend meter links to Usage")`: footer link name matches `/Today's model spend/` and has href `/usage`.
  - `test("theme switch")`: click "Switch to dark theme" → `html` has class `dark`; reload keeps it.
  - `test("Chittansh credit")`: link "A Chittansh AI project" has href `https://chittansh.com`.
  - `test("no notifications bell")`: `getByRole("button", {name: "Notifications"})` count 0.
  - `test("mobile drawer")`: as today, at 390px.
- [ ] **Step 2: Run** `npx playwright test e2e/shell.spec.ts` — Expected: FAIL.
- [ ] **Step 3: Implement.** Delete what nothing imports any more (`EmployeeNavList`, `notifications.tsx`, `listNotifications`); grep tests that import them and drop those cases.
- [ ] **Step 4: Run** the spec and `npm run typecheck && npm run lint && npm test` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(studio): the new sidebar: one item per home, spend meter, Chittansh credit`.

### Task 6: Routes: Connections, redirects, `/kit` out of the shell

**Files:**
- Move: `apps/studio/app/(studio)/integrations/` → `apps/studio/app/(studio)/connections/`
- Move: `apps/studio/app/(studio)/kit/` → `apps/studio/app/kit/` (outside the session-guarded shell; still not linked)
- Delete: `apps/studio/app/(studio)/templates/` (the template data and card stay; onboarding uses them)
- Modify: `apps/studio/next.config.ts` (`redirects()`), every in-app link to `/integrations` or `/templates` (grep `apps/studio`), `lib/home.ts` + its test (connection href → `/connections`), the sidebar's Connections href, and the API's OAuth return path if it names `/integrations` (grep `services/zerolag/zerolag/connections` for `/integrations` and keep the old path working through the redirect).
- Test: `apps/studio/e2e/global-pages.spec.ts` (update), new cases below.

- [ ] **Step 1: Add e2e cases** to `global-pages.spec.ts`: `/templates` → URL ends `/agents/new/prj_…` or `/agents/new` (today's New agent start); `/integrations` → `/connections` and the h1 "Connections" is visible; `/integrations?connected=gmail` keeps its query (OAuth return flash still shows); `/kit` loads without the sidebar.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement** the moves and `redirects()` (`/integrations/:path*` → `/connections/:path*`, `/templates` → `/agents/new`, both `permanent: false`); update links and the unit test.
- [ ] **Step 4: Run** the spec, `npm test`, `npm run typecheck` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(studio): Connections at /connections; Templates and /integrations redirect; kit leaves the shell`.

### Task 7: ⌘K palette

**Files:**
- Create: `apps/studio/components/studio/command-palette.tsx`, `apps/studio/lib/palette.ts`
- Modify: `apps/studio/components/studio/app-shell.tsx` (mount once; ⌘K / Ctrl+K listener), `sidebar.tsx` (the search button opens it; the mobile header gets a search icon button)
- Test: `apps/studio/tests/palette.test.ts`, `apps/studio/e2e/shell.spec.ts` (add cases)

**Interfaces:**
- Produces: `paletteItems(query: string, agents: {id: string; name: string; href: string}[]): PaletteItem[]` in `lib/palette.ts`, where `PaletteItem = { label: string; hint: string; href?: string; startAgent?: string }`. Pages: Home, Assistant, Approvals, Agents, Knowledge, Memory, Connections, Usage, Settings. With a non-empty query the first item is `{ label: "Make it a job: “<query>”", hint: "New agent", startAgent: query }` (stage 2 adds a Delegate item above it).

- [ ] **Step 1: Write failing tests**: `paletteItems("", agents)` lists every page then every agent; `paletteItems("app", agents)` puts the "Make it a job" item first and keeps only labels containing "app" (case-insensitive) after it; e2e: Ctrl+K opens a dialog named "Search or hand over"; typing "usage" + Enter goes to `/usage`; Escape closes and returns focus to the opener; the palette has no axe violations.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement** with the existing `Dialog` primitive (`components/ui/dialog.tsx`), a combobox input and a listbox (arrow keys, Enter, `aria-activedescendant`); agents from the existing project/employee list helpers; `startAgent` calls `startDraft` and goes to `/agents/new/<id>`.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `feat(studio): ⌘K palette to find any page or agent, or start one`.

### Task 8: Sign-in and sign-up, split screen

**Files:**
- Modify: `apps/studio/app/(auth)/sign-in/page.tsx`, `apps/studio/app/(auth)/sign-up/page.tsx`
- Create: `apps/studio/components/studio/auth-art.tsx`
- Test: `apps/studio/e2e/auth.spec.ts` (update selectors only where copy changed)

Port the prototype's `#sign-in` / `#sign-up`: form on paper (left), deep-ink panel (right, hidden below 900px) headed "Work you can hand over and *stop checking.*" with a static "While you were away" card of four generic example lines (no company names: "An AI employee answered 7 customer emails", "A quote waits for your OK because it has prices", "Saved tests: 18 of 18 pass", "Nothing changed without your OK") and the three pills "Every change tested", "Versioned", "Undo any time"; "A Chittansh AI project" credit at the bottom left. Keep today's fields, validation, requests and redirects. Remove the dead "Forgot password?" link and add no OAuth buttons. Sign-up keeps invite-only behaviour and adds the line "Zerolag is invite-only for now. No invite? Book a call with the founders." linking `BOOK_A_CALL_URL`.

- [ ] **Step 1: Update** `auth.spec.ts` for any changed copy and add `test("no forgot-password link")` and `test("sign-up shows the invite line")` (link href `https://cal.com/sirisha-pudota/intro`).
- [ ] **Step 2: Run** — Expected: the new cases FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `npx playwright test e2e/auth.spec.ts` — Expected: PASS (including the existing sign-out and second-account cases).
- [ ] **Step 5: Commit** `feat(studio): sign-in and sign-up in the landing's split-screen look`.

### Task 9: Re-skin sweep and full check

**Files:**
- Modify: any component with hard-coded old colours or Geist-era styling found by the sweep
- Test: `apps/studio/e2e/look.spec.ts` (add axe sweep), existing specs

- [ ] **Step 1: Add** `test("main pages pass axe in both themes")` to `look.spec.ts`: for `/home`, `/agents`, `/approvals`, `/knowledge`, `/memory`, `/connections`, `/usage`, `/settings`, light and dark, `expectNoA11yViolations` and `document.documentElement.scrollWidth <= innerWidth` at 390px.
- [ ] **Step 2: Run** — note failures.
- [ ] **Step 3: Sweep** `grep -rnE "#[0-9a-fA-F]{3,6}\b|7566d8|8b7fe8|geist" apps/studio/app apps/studio/components --include=*.tsx --include=*.ts --include=*.css` (excluding `components/landing`) and replace hard-coded colours with tokens; fix whatever the axe run found (usually muted text on tinted chips: use `--muted` not `--ink-3` for text under 14px).
- [ ] **Step 4: Run** from the repo root `scripts/check ui` and `scripts/check py`, then `cd apps/studio && npm run e2e` with the Docker stack up (`docker compose -p zerolag up -d --build`) — Expected: all PASS. Specs that asserted removed things (old Home copy, Templates page, notifications, old sidebar) were rewritten in their tasks; any other failure is a regression to fix here.
- [ ] **Step 5: Commit** `fix(studio): tokens everywhere; both themes pass axe`.
