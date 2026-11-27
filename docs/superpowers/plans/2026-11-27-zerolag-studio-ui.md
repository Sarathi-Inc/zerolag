# zerolag Agent Studio — UI prototype: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A clickable prototype of zerolag Agent Studio in `apps/studio`. It has every screen from the design board and guide, matches the approved look in light and dark, works on desktop, tablet and mobile, runs on sample data behind a data seam, and serves from Docker at `http://localhost:3000`.

**Architecture:** A Next.js (App Router, TypeScript) app styled with Tailwind using the guide's tokens as CSS variables, with shadcn/ui components restyled to them, Geist type and Lucide icons. Screens get all data through async functions in `lib/data`. Today those return sample data and keep session changes in a Zustand store persisted to `sessionStorage`; later plans swap them for zerolag API calls. Playwright drives every screen at three viewport sizes, with axe accessibility checks in both themes.

**Tech Stack:**
- Next.js (latest stable, App Router), React, TypeScript
- Tailwind CSS v4, shadcn/ui on Radix, Geist (`geist` package), lucide-react
- motion (Framer Motion), zustand, next-themes
- Vitest (data-layer unit tests), Playwright + @axe-core/playwright (e2e)
- npm. All of these are OSI-licensed.

**Spec:** `docs/superpowers/specs/2026-11-27-zerolag-studio-ui-design.md` (binding), plus `agent-studio-ui-guide.md`, `Agent Studio UI Guide and Screenshots.webp` (app board) and `Agent Studio AI Workspace Suite.webp` (landing/auth/onboarding board) at the repo root (binding for look and behaviour). Every implementer reads the spec, the guide, and the board image.

## Global Constraints

- Product name on screen: **zerolag Agent Studio**, with a small "Prototype" tag next to the logo inside the app. Workspace label: the onboarding name, default **Aankit's workspace**. User: **Aankit Roy**.
- Routes: `/` is the public **landing page**, the app **Home is `/home`** (user, 2026-11-27). The in-app logo links to `/home`. Sign-in goes to `/home`, sign-up goes to `/onboarding`, and onboarding ends at `/home`.
- Light tokens are exactly those in spec §5.1 (= guide §3). Dark tokens are exactly those in spec §5.1. They are defined once as CSS variables, and no other hex colour appears in components.
- Type: Geist Sans, Inter fallback. H1 36/600, H2 28/600, H3 20/600, body 15/400, small 13, caption 12, body line-height 1.5.
- Radii: cards 14 px, inputs 12 px, buttons 10 px. Spacing on a 4 px scale. Main padding: 32 px desktop, 24 px tablet, 16 px mobile.
- Sidebar: 240 px expanded, 68 px collapsed, a drawer below 768 px. Order: workspace switcher, New agent, Agents, Templates, Integrations, divider, Usage, Settings, then the user menu at the bottom (guide §4).
- Agent tabs, in order: Overview, Test, Knowledge, Tools, Browser, Skills, Memory, Schedule, Activity, Versions, Deploy.
- Icons (Lucide, outline):

  | Item | Icon |
  |---|---|
  | Knowledge | `BookOpen` |
  | Tools | `Plug` |
  | Browser | `Globe` |
  | Skills | `Layers` |
  | Memory | `Brain` |
  | Schedule | `CalendarClock` |
  | Agents | `Bot` |
  | Activity | `Activity` |
  | Deploy | `Rocket` |
  | Settings | `Settings` |
  | Templates | `LayoutTemplate` |
  | Integrations | `Blocks` |
  | Usage | `BarChart3` |
  | Test | `FlaskConical` |
  | Versions | `History` |
  | Overview | `LayoutGrid` |

- Motion lasts 150–220 ms. Under `prefers-reduced-motion`, there are no transitions and streamed text appears instantly.
- Status is always text plus a coloured dot, never colour alone. Status words come from guide §6: Connected, Enabled, Active, Draft, Processing, Indexed, Syncing, Needs attention, Failed, Paused, Waiting, In progress, Completed.
- Breakpoints: mobile < 768, tablet 768–1279, desktop ≥ 1280. Playwright viewports: desktop 1440×900, tablet 834×1112, mobile 390×844.
- Screens and components import data only from `lib/data`, never from `lib/sample` directly. A lint rule enforces this (`no-restricted-imports`).
- Deploy offers exactly API / MCP / A2A. There is no chat widget or SDK. Deploy metrics: Conversations, Avg response time, Error rate.
- Voice follows guide §10: no fake percentages, no "autonomous" claims.
- No calls to the zerolag API from this prototype. There is no backend dependency.
- Test hygiene: Playwright tests must have no console errors or page errors (a shared fixture fails the test on any). Axe: zero `serious` or `critical` violations.

## Review Focus

1. **IME and keyboard in the composer:** Enter sends, Shift+Enter adds a newline, and Enter while composing CJK text (`isComposing`) does **not** send. Empty or whitespace-only input never sends. Test: Task 7.
2. **Long content:** a 120-character agent name, a 200-character URL source and a long tool name truncate with an ellipsis and a tooltip, and nothing overflows horizontally at 390 px. Test: Tasks 8 and 9 (a `no horizontal scroll` assertion on every agent tab at mobile).
3. **Refresh and double actions in creation:** refreshing `/agents/new/[draftId]` mid-conversation keeps the messages and the open PRD. Double-clicking **Approve** creates exactly one agent. Test: Task 7.
4. **Theme on load:** with a stored "dark" choice there is no light flash on first paint (the `html` class is set before hydration), and dark mode passes axe colour contrast. Test: Tasks 1 and 11.
5. **Empty states:** an agent with no knowledge sources, no tools, no schedules and no deployment shows the designed empty state with a primary action, never a blank area (Research Assistant is the sample). Test: Tasks 9 and 10.

---

## File structure

```
apps/studio/
  package.json, tsconfig.json, next.config.ts, postcss.config.mjs, eslint.config.mjs
  playwright.config.ts, vitest.config.ts, Dockerfile, .dockerignore
  app/
    globals.css                      tokens (light + dark), base styles
    layout.tsx                       fonts, ThemeProvider, Toaster
    (auth)/sign-in/page.tsx, (auth)/sign-up/page.tsx
    (studio)/layout.tsx              AppShell (sidebar + main)
    page.tsx                         Landing (public, outside the studio shell)
    onboarding/page.tsx              3-step onboarding (outside the studio shell)
    (studio)/home/page.tsx           Home
    (studio)/agents/page.tsx
    (studio)/agents/new/page.tsx     → redirects to /agents/new/[draftId]
    (studio)/agents/new/[draftId]/page.tsx
    (studio)/agents/[id]/layout.tsx  AgentHeader + AgentTabs
    (studio)/agents/[id]/{page,test,knowledge,tools,browser,skills,memory,schedule,activity,versions,deploy}/page.tsx
    (studio)/{templates,integrations,usage,settings}/page.tsx
    (studio)/kit/page.tsx            component gallery (review aid, not in the sidebar)
    not-found.tsx
  components/ui/*                    shadcn primitives restyled
  components/studio/*                studio components (spec §5.6)
  lib/data/{types,agents,creation,knowledge,tools,skills,memory,schedules,activity,versions,deploy,templates,integrations,usage,tokens,notifications}.ts
  lib/sample/*.ts                    sample records + creation/test scripts
  lib/store.ts                       zustand session store (sessionStorage)
  lib/utils.ts                       cn(), formatters
  e2e/fixtures.ts                    console-error guard, axe helper, viewport projects
  e2e/*.spec.ts
  tests/*.test.ts                    vitest (data layer)
docker-compose.yml                   + studio service
README.md                            + Studio section
```

---

### Task 1: Scaffold, tokens, fonts, theme, test harness

**Files:**
- Create: `apps/studio/` (Next.js app via `npx create-next-app@latest studio --ts --tailwind --eslint --app --no-src-dir --import-alias "@/*" --use-npm` run in `apps/`), `app/globals.css`, `app/layout.tsx`, `playwright.config.ts`, `vitest.config.ts`, `e2e/fixtures.ts`, `e2e/smoke.spec.ts`
- Modify: root `.gitignore` (add `apps/studio/node_modules`, `.next`, `playwright-report`, `test-results`)

**Interfaces:**
- Produces:
  - CSS variables `--primary, --primary-soft, --background, --surface, --surface-muted, --border, --text, --muted, --success, --warning, --danger`, exposed as Tailwind colours `bg-background`, `text-text`, `text-muted`, `border-border`, `bg-primary`, `bg-primary-soft`, `bg-surface`, `bg-surface-muted`, `text-success`, `text-warning`, `text-danger`.
  - Radius utilities `rounded-card` (14), `rounded-input` (12), `rounded-button` (10). Shadow `shadow-float`.
  - `next-themes` `ThemeProvider` (`attribute="class"`, `defaultTheme="system"`, storage key `zl-theme`).
  - Fixture `test` from `e2e/fixtures.ts`, which fails on `console.error` or `pageerror`, and `expectNoA11yViolations(page)` (axe; serious and critical only).
  - Playwright projects `desktop` (1440×900), `tablet` (834×1112) and `mobile` (390×844), with `webServer: npm run dev` on port 3000.
  - npm scripts: `dev`, `build`, `start`, `lint`, `typecheck` (`tsc --noEmit`), `test` (vitest run), `e2e` (playwright test).
- [ ] **Step 1: Scaffold the app** and install `geist lucide-react motion zustand next-themes clsx tailwind-merge class-variance-authority`. Dev: `@playwright/test @axe-core/playwright vitest`. Then run `npx playwright install chromium`.
- [ ] **Step 2: Write failing e2e tests** in `e2e/smoke.spec.ts`:
  - `home renders with the product name`: `/` shows text "zerolag Agent Studio". For now the page is a placeholder.
  - `body uses the light tokens`: computed `background-color` of `body` is `rgb(250, 250, 248)`, text colour is `rgb(31, 32, 39)`, and the font family contains "Geist".
  - `stored dark theme applies before paint` (Review Focus 4): `addInitScript` sets `localStorage.zl-theme = "dark"`. On `page.goto`, the `html` element has class `dark` at `domcontentloaded`, and the body background is `rgb(20, 20, 22)`.
  - `no a11y violations on home`.
- [ ] **Step 3: Run to see them fail:** `cd apps/studio && npx playwright test e2e/smoke.spec.ts --project=desktop`. Expected: FAIL.
- [ ] **Step 4: Implement** the tokens (light under `:root`, dark under `.dark`, exact values from Global Constraints), the Tailwind v4 `@theme inline` mapping, Geist via `geist/font/sans` on `<html>`, the ThemeProvider with `suppressHydrationWarning`, and a placeholder home page.
- [ ] **Step 5: Run** `npm run lint && npm run typecheck && npx playwright test e2e/smoke.spec.ts`. Expected: all pass on all 3 projects.
- [ ] **Step 6: Commit** `feat(studio): scaffold zerolag Agent Studio with design tokens, theme and test harness`.

---

### Task 2: UI primitives and the component gallery

**Files:**
- Create: `components/ui/{button,input,textarea,select,switch,checkbox,radio-group,tabs,dialog,sheet,dropdown-menu,tooltip,toast,badge,skeleton,separator,scroll-area,popover}.tsx` via `npx shadcn@latest init` and `add`, then restyled. Also `components/studio/{status-chip,empty-state,page-header,metric-card,code-snippet,logo}.tsx` and `app/(studio)/kit/page.tsx`.
- Test: `e2e/kit.spec.ts`

**Interfaces:**
- Produces:
  - `Button` variants `primary | secondary | tertiary | destructive`, sizes `sm | md | lg | icon`. `primary` is lavender fill with white text. `secondary` is a surface with a border.
  - `StatusChip({ status, label? })`, where `status` is one of `connected | enabled | active | draft | processing | indexed | syncing | needs_attention | failed | paused | waiting | in_progress | completed`. It renders a dot plus the text, and the dot colour comes from the status: success for connected/enabled/active/indexed/completed, warning for needs_attention/processing/syncing/in_progress, danger for failed, muted for draft/paused/waiting.
  - `EmptyState({ icon, title, body, action? })`.
  - `PageHeader({ title, description?, actions? })`.
  - `MetricCard({ label, value, delta? })`.
  - `CodeSnippet({ code, language, label? })`: a copy button that shows a "Copied" toast.
  - `Logo({ collapsed? })`: a lavender asterisk mark in SVG, drawn in-house, plus "zerolag Agent Studio" and the "Prototype" tag.
  - `/kit` shows every variant, light and dark side by side via a scoped `.dark` wrapper.
- [ ] **Step 1: Write failing tests** in `e2e/kit.spec.ts`:
  - `kit shows all button variants`: 4 buttons named "Primary", "Secondary", "Tertiary", "Delete". The primary background is `rgb(117, 102, 216)` and its radius is `10px`.
  - `status chips carry text`: every status in the list renders its human label, e.g. `needs_attention` → "Needs attention".
  - `copy snippet`: clicking copy writes to the clipboard (grant permissions) and shows the "Copied" toast.
  - `kit has no a11y violations`.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and `npx playwright test e2e/kit.spec.ts`. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): restyled UI primitives, status chips and component gallery`.

---

### Task 3: Data seam, sample data and session store

**Files:**
- Create: `lib/data/*.ts` (see File structure), `lib/sample/*.ts`, `lib/store.ts`, `eslint.config.mjs` rule
- Test: `tests/data.test.ts`, `tests/store.test.ts`

**Interfaces:**
- Produces:
  - Types in `lib/data/types.ts`, per spec §5.7 and "Answers to the builder check" 1. Key shapes:
    - `Agent { id, name, description, status: "active"|"draft"|"needs_attention"|"paused", template: "chat"|"io", model, updatedAt, capabilities: Record<CapabilityKey, {count:number; state: Status}> }`, where `CapabilityKey = "knowledge"|"tools"|"browser"|"skills"|"memory"|"schedule"`.
    - `ModelToken`, mirroring the API: `{ id, name, purpose, prefix, created_at, last_used_at, revoked_at }`.
    - `UsageSummary { spent_usd, cap_usd, remaining_usd, resets_at }`.
    - `Prd` with the Level 1 §5.3 fields.
  - Async functions, each with a simulated delay of 150–400 ms (`SAMPLE_DELAY_MS`, set to 0 when `process.env.NEXT_PUBLIC_SAMPLE_DELAY === "0"`, which the e2e config uses):
    - `listAgents()`, `getAgent(id)`
    - `listSources(agentId)`, `addSource(agentId, input)`, `removeSource(agentId, id)`
    - `listTools`, `listSkills`, `listMemory`, `listSchedules`, `listActivity`, `listVersions`
    - `getDeployment(agentId)` (returns `null` for an undeployed agent)
    - `listTemplates`, `listIntegrations`
    - `getUsage()`, `listTokens()`, `createToken(name) → {token: ModelToken; plaintext: string}`, `revokeToken(id)`
    - `listNotifications()`
    - creation: `createDraft(prompt) → draftId`, `getDraft(id)`, `advanceDraft(id, reply)`, `approvePrd(id)`, `getBuild(id)`, `finishDraft(id) → agentId`
  - Sample content, per spec "Answers" 3: the 4 agents with the exact statuses, the board's knowledge sources (Product Documentation.pdf 4.2 MB · 124 pages Indexed; help.acme.com 323 pages · Auto-sync (daily) Indexed; Returns & Refund Policy.pdf 1.1 MB · 16 pages Indexed), the 4 template cards from the board (Customer support, Research assistant, Sales automation, Report scheduler), and the creation scripts (support, research, sales, reports, generic) as data in `lib/sample/scripts.ts`.
  - The Zustand store in `lib/store.ts` holds session mutations (new agents, drafts, added sources, tokens, last-visited tab per agent, sidebar collapsed). It is persisted to `sessionStorage` under key `zl-studio`, except sidebar collapsed, which goes to `localStorage`.
- [ ] **Step 1: Write failing vitest tests:**
  - `listAgents returns the 4 sample agents in order`, with the exact statuses.
  - `getDeployment` returns null for Research Assistant.
  - `addSource` then `listSources` includes the new source with status "processing".
  - `createToken` returns a plaintext starting with `zlm_` exactly once: `listTokens` never contains a plaintext field.
  - `createDraft("Build a customer support agent")` picks the support script, while `"something odd"` picks the generic one.
  - `finishDraft` called twice for one draft returns the same agentId and creates one agent (Review Focus 3).
  - Store persistence: state written, the store re-created from `sessionStorage`, and the drafts survive.
- [ ] **Step 2: Run** `npm test`. Expected: FAIL.
- [ ] **Step 3: Implement**, plus the eslint `no-restricted-imports` rule blocking `@/lib/sample/*` outside `lib/data` and `tests`.
- [ ] **Step 4: Run** `npm test && npm run lint && npm run typecheck`. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): data seam with sample data and session store`.

---

### Task 4: App shell: sidebar, user menu, sign-in/up, 404

**Files:**
- Create: `app/(studio)/layout.tsx`, `components/studio/{app-shell,sidebar,workspace-switcher,user-menu,nav-item,notifications,auth-split,stepper,wave-motif}.tsx`, `app/(auth)/sign-in/page.tsx`, `app/(auth)/sign-up/page.tsx`, `app/onboarding/page.tsx`, `app/not-found.tsx`
- Test: `e2e/shell.spec.ts`

**Interfaces:**
- Consumes: `Logo`, UI primitives, `listNotifications`, the store (sidebar collapsed).
- Produces:
  - `AppShell` with the sidebar exactly per Global Constraints and the active item highlighted (`bg-primary-soft text-primary`). The collapse toggle (`aria-label="Collapse sidebar"` / `"Expand sidebar"`) shows tooltips on icons when collapsed. Below 768 px a top bar has a menu button that opens the sidebar in a `Sheet`.
  - The workspace switcher is a dropdown with "Aankit's workspace" checked and "Teams — coming later" disabled.
  - The user menu (Aankit Roy) has Profile, Theme (Light / Dark / System radio), and Sign out (goes to `/sign-in`).
  - The notifications bell is a popover with sample items.
  - Sign-in and sign-up use the **split layout from the second board** (spec §5.3 rows `/sign-in`, `/sign-up`: left panel with wave motif, headline and ticks, hidden on mobile; right panel with Google/GitHub buttons, "or", fields, password show/hide, primary button, cross-link). Sign-in goes to `/home`, sign-up goes to `/onboarding`, and empty or invalid fields show inline errors.
  - `/onboarding`, per the spec row: a 3-step `Stepper` (Workspace → Use case → Finish). The workspace name sets the store's `workspaceName`, and the switcher shows it. The URL preview is `<slug>.zerolag.app`. Step 2 is single-select over the 4 templates, with Skip. Finish goes to `/home?prompt=<chosen template prompt>`.
  - `WaveMotif` is a shared SVG (CSS variables only, Ruling R1) used by the auth panels and the landing page.
- [ ] **Step 1: Write failing tests:**
  - `sidebar order`: nav item names in order: New agent, Agents, Templates, Integrations, Usage, Settings (desktop).
  - `active item`: on `/usage`, Usage has `aria-current="page"`.
  - `collapse persists`: collapse, reload, and it stays collapsed with width 68 px.
  - `mobile drawer`: at mobile, the sidebar is hidden, the menu button opens it, and choosing Agents navigates and closes the drawer.
  - `theme switch`: User menu → Dark sets the `html.dark` class, which persists across reload.
  - `sign-in validates then enters`: empty submit shows "Enter your email". Valid input lands on `/home`. "Continue with Google" also lands on `/home`.
  - `sign-up → onboarding → home`: sign up, then on step 1 type "Acme": the URL preview shows `acme.zerolag.app`. Create workspace, choose "Customer support", Finish → `/home` with the composer pre-filled, and the sidebar switcher shows "Acme".
  - `auth split hides left panel on mobile`: at mobile the left panel is not visible and the form is full width.
  - `logo goes home`: clicking the sidebar logo goes to `/home`.
  - `unknown route shows 404` with a link home.
  - A11y on `/home`, `/sign-in`, `/sign-up`, `/onboarding` and the 404, in both themes.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and `npx playwright test e2e/shell.spec.ts`. Expected: pass on all 3 projects.
- [ ] **Step 5: Commit** `feat(studio): app shell, navigation, sign-in, sign-up and onboarding`.

---

### Task 5: Home, Templates, Agents list

**Files:**
- Create: `app/(studio)/home/page.tsx`, `app/(studio)/templates/page.tsx`, `app/(studio)/agents/page.tsx`, `components/studio/{composer,template-card,agent-row}.tsx`
- Test: `e2e/home.spec.ts`

**Interfaces:**
- Consumes: `listTemplates`, `listAgents`, `createDraft`.
- Produces:
  - `Composer({ placeholder, chips?: boolean, onSubmit(text), autoFocus?, disabled? })` is shared with Task 7. It auto-grows to 8 lines, Enter sends, Shift+Enter adds a newline, Enter is ignored while `isComposing`, the send button is disabled when the text is empty, and the chips are Attach · Knowledge · Tools · Browser · Skills · Schedule (each inserts a hint such as "Use my knowledge base: ").
  - Home matches board 1: the "AGENT BUILDER" eyebrow, the H1 "Build intelligent agents for your business", the supporting line "Describe what you need in plain English. I'll design, build, and deploy a production-ready AI agent for you.", the composer (placeholder "What would you like to build?"), "Get started with a template" with 4 cards and "View all →", and "Recent agents" (up to 4 rows: name, status chip, updated relative time).
  - A restrained line motif (a thin SVG on the right of the hero, under 6% opacity) appears only on Home, per guide §7.
  - Submitting the composer calls `createDraft(text)` and navigates to `/agents/new/[draftId]`.
  - Templates: a gallery grouped by use case. "Use template" goes to `/home?prompt=<encoded>`, and Home pre-fills the composer from `?prompt`.
  - Agents: a search box, a status filter (All / Active / Draft / Needs attention / Paused), and rows linking to `/agents/[id]`. Empty search shows "No agents match".
- [ ] **Step 1: Write failing tests:**
  - (all Home tests visit `/home`)
  - `home matches the board copy`: the exact eyebrow, H1, placeholder, 4 template titles and section titles.
  - `composer is the focal point`: the composer is visible above the fold at all 3 viewports.
  - `template fills the composer`: Templates → Customer support → "Use template" → home composer contains the template prompt.
  - `submit starts a creation draft`: typing and pressing Enter goes to the URL `/agents/new/<id>`.
  - `agents filter`: the Draft filter shows only Research Assistant. Searching "zzz" shows "No agents match".
  - A11y on `/home`, `/templates` and `/agents`.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and the spec file. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): home, templates and agents list`.

---

### Task 6: Integrations, Usage, Settings

**Files:**
- Create: `app/(studio)/{integrations,usage,settings}/page.tsx`, `components/studio/{integration-card,usage-chart,token-table}.tsx`
- Test: `e2e/global-pages.spec.ts`

**Interfaces:**
- Consumes: `listIntegrations`, `getUsage`, `listTokens`, `createToken`, `revokeToken`.
- Produces:
  - Integrations: search plus a grid of Gmail, Slack, Shopify, Notion, Postgres, Webhook, MCP server, Google Drive, HubSpot and Stripe. Each card has an icon (a Lucide stand-in, no brand logos), a one-line description and a state (Connected / Connect). Connect opens a dialog explaining what it allows, with an Authorize button that marks it Connected for the session.
  - Usage:
    - Today: spent of cap, with a progress bar and the "Resets at 00:00 UTC" caption.
    - A 7-day bar chart in SVG with axis labels and accessible text.
    - "By model" and "By agent" tables, as stacked rows on mobile.
  - Settings, in sections:
    - Profile: name and email, read-only.
    - Model tokens: a table; "Create token" opens a dialog asking for a name, then shows the plaintext once in a `CodeSnippet` with "You won't see this again". The list shows the prefix only. Revoke opens a confirm dialog, then the row shows "Revoked".
    - Appearance: Light / Dark / System.
    - API: shows the gateway base URL `http://localhost:8000/gateway` with a copy button.
- [ ] **Step 1: Write failing tests:**
  - `token shown once`: create "laptop", the plaintext matching `/^zlm_/` is visible in the dialog, close it, and the plaintext is not in the page; the row shows the prefix.
  - `revoke needs confirmation`: revoke → confirm dialog → cancel leaves the row active; revoke → confirm marks it Revoked.
  - `usage numbers`: shows "$0.42 of $5.00" (sample) and a chart with 7 bars that has an accessible name.
  - `integration connect`: Slack → Connect → Authorize, and the card shows "Connected".
  - `mobile tables stack`: at mobile, no horizontal scroll on `/usage` and `/settings`.
  - A11y on all three pages.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and the spec file. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): integrations, usage and settings`.

---

### Task 7: Creation flow: conversation, question cards, PRD panel, build progress

**Files:**
- Create: `app/(studio)/agents/new/page.tsx`, `app/(studio)/agents/new/[draftId]/page.tsx`, `components/studio/{conversation,message,streaming-text,question-card,checklist-summary,prd-panel,build-progress}.tsx`
- Test: `e2e/create.spec.ts`

**Interfaces:**
- Consumes: `Composer` (Task 5) and the creation functions (Task 3).
- Produces:
  - `/agents/new` calls `createDraft("")` and redirects to the draft page, which shows an empty conversation with the composer focused.
  - Draft page header: back arrow to `/agents`, then "New agent", or the draft title once it is known.
  - User messages are right-aligned in a soft surface. Assistant messages are left-aligned with the logo mark, and their text width is capped at 680 px.
  - `StreamingText` reveals words over about 600 ms, or instantly under reduced motion. Its `aria-live="polite"` region announces when a message completes.
  - The support script follows board 2:
    1. "I can build that for you. Here's what I'm thinking:"
    2. A `ChecklistSummary` with 3 items.
    3. "A few quick questions to get started."
    4. A `QuestionCard` "Where should I retrieve order information from?" with options Shopify / Custom API / I'll explain later as a radio group, plus a "Skip" link.
    5. A second card "How should the agent sound?" (Friendly / Professional / Concise).
    6. "Here's the plan", which opens the PRD panel.
  - `PrdPanel`:
    - Placement: a right side panel about 44% wide on desktop, a sheet on tablet, full screen on mobile.
    - Shows the PRD fields (spec §5.4) and a "v1" chip.
    - **Approve** is disabled after the first click; it calls `approvePrd` and starts `BuildProgress`.
    - **Request changes** focuses the composer with the placeholder "What should change?". The next user message produces PRD "v2" with the changed field highlighted.
  - `BuildProgress` has 5 stages (spec §5.5). States: waiting, in_progress, completed (sample timing about 700 ms each, instant when `NEXT_PUBLIC_SAMPLE_DELAY=0`). There are no percentages. At the end it shows "Your agent is ready to test" with **Open agent** (goes to `/agents/[newId]`) and **Test it** (goes to `/agents/[newId]/test`), via `finishDraft`.
  - The draft state persists in the store, so a refresh restores it.
- [ ] **Step 1: Write failing tests:**
  - `support flow end to end`:
    1. From Home (`/home`), type "Build a customer support agent that can answer questions using our documentation, check order status and escalate complex issues to our support team."
    2. The user message is shown, then the checklist has 3 items.
    3. Choose "Shopify", then "Friendly".
    4. The PRD panel opens with the title and a "v1" chip.
    5. Approve.
    6. The 5 stages reach Completed and "Your agent is ready to test" appears.
    7. Open agent goes to `/agents/<new id>`, and the Agents list includes the new agent at the top.
  - `request changes makes v2`: in the PRD, Request changes, type "Make it more formal", and the chip shows "v2".
  - `refresh keeps the draft` (Review Focus 3): mid-questions, reload, and the same messages and card are visible. With the PRD open, reload, and it is still open.
  - `double approve creates one agent` (Review Focus 3): double-click Approve, finish, and Agents contains exactly one new agent.
  - `composer keys` (Review Focus 1): Shift+Enter inserts a newline without sending. Enter with only spaces doesn't send. A keydown Enter dispatched with `isComposing: true` doesn't send.
  - `mobile PRD is full screen`: at mobile, the PRD sheet covers the viewport and has a close control.
  - A11y on the draft page with the PRD open, in both themes.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and the spec file. Expected: pass on all 3 projects.
- [ ] **Step 5: Commit** `feat(studio): creation conversation, PRD side panel and build progress`.

---

### Task 8: Agent shell, Overview, Test playground

**Files:**
- Create: `app/(studio)/agents/[id]/layout.tsx`, `app/(studio)/agents/[id]/page.tsx`, `app/(studio)/agents/[id]/test/page.tsx`, `components/studio/{agent-header,agent-tabs,capability-card,tool-execution,citation}.tsx`
- Test: `e2e/agent.spec.ts`

**Interfaces:**
- Consumes: `getAgent`, `listActivity`, `listVersions`, the test script, the store (last tab).
- Produces:
  - Agent header, per board 3: back arrow, name, status chip, description, Share (copies the URL and shows a toast), a ⋯ menu (Duplicate, Pause, Delete opening a confirm, all prototype actions with toasts), **Test** (secondary) and **Deploy** (primary) buttons.
  - Agent tabs in Global Constraints order, `role="tablist"`, scrolling horizontally on narrow screens, with the active one underlined in primary.
  - The last visited tab per agent is remembered. Opening `/agents/[id]` from the list goes to the last tab, or to Overview.
  - Long names truncate with a tooltip (Review Focus 2).
  - Overview, per board 3:
    - "Agent capabilities" shows 6 `CapabilityCard`s in a 3-column grid on desktop, 2 on tablet, 1 on mobile. Each has an icon, name, count line ("12 sources", "6 integrations", "Web automation", "4 skills", "Persistent, user & agent", "3 schedules") and a status chip, and links to its tab.
    - Below it: "Recent activity" (5 rows) and "Version" (current version with a link to Versions).
  - Test, per board 4:
    - A "Test session · not visible to customers" banner with a Reset button.
    - The chat, and the composer "Ask a follow-up question…".
    - Assistant replies come from the test script and show `ToolExecution` rows (e.g. "Tool: Search knowledge base · returns-policy.pdf"), collapsed by default and expandable to show input and output JSON.
    - Citations appear as chips, plus a latency caption ("1.2s").
    - "Ask the builder to change this" opens the creation-style composer, prefilled.
- [ ] **Step 1: Write failing tests:**
  - `tabs in order`: the 11 tab names in order. On mobile the tablist scrolls (scrollWidth > clientWidth) and the page has no horizontal scroll.
  - `capability cards link`: click Knowledge → URL `/agents/<id>/knowledge`, and that tab is active.
  - `last tab remembered`: visit Knowledge, go to Agents, open the agent, and it lands on Knowledge.
  - `test playground`: ask "What's your return policy?". The reply text matches the board ("Our return policy allows returns within 30 days…"). The tool row is collapsed; expand it and the input JSON is visible.
  - `long name truncates` (Review Focus 2): a sample agent with a 120-character name (add it to the sample data as "Long Name Fixture", status draft, hidden from Home's recent list) truncates in the header with no horizontal scroll at mobile, and hovering shows the full name.
  - A11y on Overview and Test, both themes.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and the spec file. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): agent header, tabs, overview and test playground`.

---

### Task 9: Knowledge, Tools, Browser, Skills

**Files:**
- Create: `app/(studio)/agents/[id]/{knowledge,tools,browser,skills}/page.tsx`, `components/studio/{source-row,add-source-dialog,tool-row,tool-catalog-sheet,domain-list,skill-sheet}.tsx`
- Test: `e2e/capabilities-a.spec.ts`

**Interfaces:**
- Consumes: the matching `lib/data` functions.
- Produces (spec §5.3 rows):
  - Knowledge: the "Knowledge sources" header with **Add source**. Rows show the file or link icon, name, meta and status chip, and a ⋯ menu (Re-sync, Remove with confirm). The Add source dialog has Upload file (drag and drop zone; the selected file name is added as Processing, then flips to Indexed after a sample delay), Website (a URL field with validation), and Connected source (a list linking to Integrations). The "Retrieval" section has a citations switch and a "Results per answer" select. Empty state: "Connect a knowledge source".
  - Tools: connected tools with state, "last used", and a Permissions popover listing scopes; Disconnect / Reconnect. **Add tool** opens a catalog `Sheet` with search, and choosing one opens a credential form where the secret is a password input, shown as `••••••••` after saving. Empty state.
  - Browser: an Enable switch, an allowed-domains list (add/remove with domain validation), credential references (names only), Download/Upload permission switches, screenshot/trace switches, "Ask before" approval gates (Purchases, Payments, Form submissions, Sending messages) as checkboxes, and a recent runs list.
  - Skills: rows with name, description, version and status, plus an Enable switch. "New skill" and row click open a `Sheet` editor (name, description, instructions textarea, inputs/outputs, tool dependencies multi-select) with Save and "Test skill" (a toast).
- [ ] **Step 1: Write failing tests:**
  - `knowledge add website`: Add source → Website → "not a url" shows "Enter a valid URL". `https://docs.example.com` adds a row that is "Processing" and then "Indexed".
  - `knowledge remove needs confirm`.
  - `knowledge empty state` (Review Focus 5): Research Assistant → Knowledge shows "Connect a knowledge source" with a primary button.
  - `long URL source truncates` (Review Focus 2): add a 200-character URL, with no horizontal scroll at mobile.
  - `tool secret masked`: add the "Webhook" tool, save a secret, and the field shows `••••••••`, not the secret.
  - `browser domain validation`: "bad domain!" is rejected. "example.com" is added and removed.
  - `skill editor saves`: create skill "Refund lookup", and it appears in the list as Enabled.
  - `no horizontal scroll at mobile` on all four tabs.
  - A11y on all four tabs.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and the spec file. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): knowledge, tools, browser and skills screens`.

---

### Task 10: Memory, Schedule, Activity, Versions, Deploy

**Files:**
- Create: `app/(studio)/agents/[id]/{memory,schedule,activity,versions,deploy}/page.tsx`, `components/studio/{memory-entry,schedule-form,run-row,version-row,deploy-panel}.tsx`
- Test: `e2e/capabilities-b.spec.ts`

**Interfaces:**
- Consumes: the matching `lib/data` functions, `getDeployment`.
- Produces (spec §5.3 rows):
  - Memory: a policy card (scope: Conversation only / Per user / Per agent / Both), a retention select (7 / 30 / 90 days / Forever), a privacy note, and an entries list (user or agent scope, text, created) with edit and delete. Delete asks to confirm.
  - Schedule: schedule rows with a human summary ("Every weekday at 09:00 · Asia/Kolkata"), next and previous run, and a status chip; Enable/Pause/Edit. New/Edit opens a form with one-time or recurring, frequency, time, a **timezone select that is always shown** (defaults to the browser's zone, displayed), and a failure handling select. History is listed per schedule.
  - Activity: a filter bar (All / Runs / Tools / Browser / Schedules / Errors). Rows show the type icon, summary, status, time and duration, and expand to details including retries.
  - Versions: rows with version, change summary, author/source and created time. **Restore** asks to confirm, then shows a toast "Restored v3 as a new version" and adds a row.
  - Deploy, per board 6:
    - The "Deployment" card shows "Published and live", last updated, the deployed version, **Update deployment** (primary) and **Roll back** (confirm).
    - The "Use your agent" card has tabs **API / MCP / A2A**: API is the endpoint `http://localhost:8000/agents/<slug>/v1/runs` plus a curl snippet; MCP is a JSON client config with `url: …/mcp`; A2A is the agent card URL `…/.well-known/agent-card.json`. Every snippet uses the placeholder `$AGENT_API_KEY`, never a real key.
    - Authentication guidance text.
    - 3 `MetricCard`s: Conversations 12.4K ↑24%, Avg response time 1.2s ↓18%, Error rate 0.8% ↓0.3 pt.
    - For an undeployed agent: an empty state "Your agent isn't deployed yet" with a **Deploy** button that runs a short progress sequence and then shows the live card.
- [ ] **Step 1: Write failing tests:**
  - `deploy tabs`: exactly the tabs "API", "MCP", "A2A". Each snippet copies, and none contains `zlm_` or `sk-`.
  - `deploy empty state` (Review Focus 5): Research Assistant → Deploy shows "Your agent isn't deployed yet"; Deploy → "Published and live".
  - `metrics`: the three labels match, with no "Resolution rate".
  - `schedule shows timezone`: every schedule row contains a timezone, and the form's timezone select is visible.
  - `version restore confirms`.
  - `activity filter`: Errors shows only rows with the Failed status.
  - `memory delete confirms`.
  - `empty states` (Review Focus 5): Research Assistant → Schedule and Tools each show an empty state with an action.
  - `no horizontal scroll at mobile` on all five tabs, plus a11y on all five in both themes.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and the spec file. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): memory, schedule, activity, versions and deploy screens`.

---

### Task 11: Landing page

**Files:**
- Create: `app/page.tsx`, `components/landing/{site-nav,hero,app-preview,capability-strip,pricing-note,demo-dialog,site-footer}.tsx`
- Test: `e2e/landing.spec.ts`

**Interfaces:**
- Consumes: `Logo`, `WaveMotif` (Task 4), the sidebar and conversation components (Tasks 4 and 7) for the app preview, `Button`, `Dialog`.
- Produces the landing page exactly per the spec row `/` and the top half of the second board (`Agent Studio AI Workspace Suite.webp`):
  - **Site nav:** logo (without the Prototype tag), Product / Solutions / Resources dropdowns (Radix menus whose items link to `#capabilities`, `#how-it-works`, `#pricing`), Pricing (scrolls to `#pricing`), **Log in** (to `/sign-in`) and **Get started →** (to `/sign-up`). On mobile it collapses into a menu button with a sheet.
  - **Hero:** the pill "✦ Build • Automate • Deploy", the H1 "Build, customize and deploy AI agents in minutes" with "AI agents" in primary, the subtext, **Get started free →** and **Watch demo · 2 min** (a dialog with a 16:9 placeholder and the text "Demo video coming soon").
  - **App preview:** a non-interactive card (`aria-hidden="true"`, `inert`) rendering the real sidebar and a creation-chat snippet with the board's text, ending in the "Customer Support Agent · Ready · View agent" card. It is hidden below 1024 px.
  - **Capability strip** (`#capabilities`): the 6 items with Lucide icons and the board copy. 6 columns on desktop, 3 on tablet, 2 on mobile.
  - `#how-it-works`: 3 short steps (Describe → Review the plan → Test and deploy).
  - `#pricing`: "Free during the preview", with a Get started button. No invented prices.
  - Footer: the product name, plus Terms and Privacy as plain text links to `#`.
  - The wave motif sits behind the hero and the strip, with CSS variables only (Ruling R1).
- [ ] **Step 1: Write failing tests:**
  - `landing matches the board copy`: the pill text, the H1 text, "AI agents" coloured `rgb(117, 102, 216)`, the subtext, and both hero buttons.
  - `navigation`: Log in → `/sign-in`, Get started → `/sign-up`, Get started free → `/sign-up`, Pricing scrolls `#pricing` into view.
  - `demo dialog`: Watch demo opens a dialog, and Escape closes it with focus returned to the button.
  - `capability strip`: 6 items in board order.
  - `preview is decorative`: the preview card is `aria-hidden` and hidden at tablet and mobile.
  - `mobile nav`: at mobile the menu button opens the sheet and its Log in works. No horizontal scroll.
  - A11y on `/` in both themes.
- [ ] **Step 2: Run to see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** lint, typecheck and the spec file on all 3 projects. Expected: pass.
- [ ] **Step 5: Commit** `feat(studio): public landing page`.

---

### Task 12: Full sweep, Docker, README

**Files:**
- Create: `apps/studio/Dockerfile`, `apps/studio/.dockerignore`, `e2e/sweep.spec.ts`
- Modify: `docker-compose.yml` (a `studio` service), `README.md`, `apps/studio/next.config.ts` (`output: "standalone"`)

**Interfaces:**
- Produces:
  - `e2e/sweep.spec.ts` covers every route:
    - routes: `/` (landing), `/home`, `/sign-in`, `/sign-up`, `/onboarding`, `/agents`, `/agents/new` (follows the redirect), `/templates`, `/integrations`, `/usage`, `/settings`, `/kit`, and all 11 tabs for Customer Support Agent and for Research Assistant
    - checks on each route, at each of the 3 viewports, in light and dark: no console errors, no horizontal scroll, and no serious or critical axe violations
    - a full-page screenshot saved to `test-results/screens/<route>-<viewport>-<theme>.png`
  - The Dockerfile is multi-stage: `node:22-alpine` deps → build (`NEXT_PUBLIC_SAMPLE_DELAY` unset) → runtime with the standalone output, a non-root user, and `EXPOSE 3000`.
  - The compose `studio` service builds `apps/studio` on port `3000:3000` with a healthcheck on `/`.
  - README: a "zerolag Agent Studio (UI prototype)" section covering what it is (sample data, not wired to the API yet), `cd apps/studio && npm install && npm run dev`, tests (`npm test`, `npm run e2e`), `docker compose up -d --build studio` → `http://localhost:3000`, and the screenshot location.
- [ ] **Step 1: Write the sweep test.** Run it and expect failures only where earlier tasks missed something; fix those.
- [ ] **Step 2: Add the Dockerfile and compose service.** Run `docker compose up -d --build studio`, then `curl -sf localhost:3000` returns 200 (the landing page) and the HTML contains "zerolag Agent Studio".
- [ ] **Step 3: Run everything:** `npm run lint && npm run typecheck && npm test && npm run e2e`. Expected: all pass.
- [ ] **Step 4: Commit** `feat(studio): full-route sweep, Docker service and README`.

---

## Done when

- Every route renders on all 3 viewports in light and dark with no console errors, no horizontal scroll, and no serious or critical axe violations.
- The entry flow (Landing → Get started → Sign up → Onboarding → Home) and the main flow (Home → creation chat → questions → PRD panel → Approve → build progress → new agent → Test → Knowledge → Deploy → Settings tokens) works by mouse and keyboard.
- `docker compose up -d --build` serves the Studio on `:3000` beside the API on `:8000`.
- The screenshots in `test-results/screens/` are ready for the user's visual review against the board.
