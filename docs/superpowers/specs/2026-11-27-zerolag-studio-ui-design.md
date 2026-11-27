# zerolag Agent Studio — UI prototype design

Date: 2026-11-27
Status: draft, awaiting approval
Inputs: `agent-studio-ui-guide.md` (repo root, v1.0, "Quiet Luxury × Modern AI"), the app design board `Agent Studio UI Guide and Screenshots.webp`, and the landing/auth/onboarding board `Agent Studio AI Workspace Suite.webp` (both at the repo root). Both are binding for look and behaviour unless this doc says otherwise.

## 1. Intent

Build the web app for **zerolag Agent Studio** (the product name on screen, user 2026-11-27) exactly to the approved design. This comes **before Plan 2**, so that the creation chat, PRD approval and later capability work all land in a finished, premium shell.

It is a **clickable prototype with sample data** (user's choice). Every screen and interaction works in the browser, but the data comes from a sample-data layer, not the zerolag API. It is still built as the **real frontend** (approach A, user's choice). Each later plan replaces sample data with real API calls one screen at a time, so nothing is thrown away.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Every screen on the design board, plus every screen in the guide's §5 (13 screens), plus sign-in, sign-up, agents list, templates, integrations catalog, usage and settings. All are reachable through the guide's navigation model.
2. The look matches the design board and guide §3: tokens, Geist type scale, radii, spacing, borders, restrained lavender.
3. Desktop, tablet and mobile layouts per guide §8. Light and dark themes with the same hierarchy (guide §12 checklist).
4. Interactions feel real:
   - The composer starts a creation conversation.
   - The scripted assistant streams replies and asks question cards.
   - The PRD opens in a side panel with Approve / Request changes.
   - Build progress walks through its stages.
   - The new agent opens on Overview.
   - Test, knowledge, deploy, tokens and theme controls all respond.
5. A data seam: screens read only from `lib/data/*` async functions. Later plans swap these functions for API calls without touching screens.
6. Accessibility per guide §9 (WCAG AA, keyboard, focus, labels, reduced motion).
7. Runs locally and in Docker Compose beside the API.

**Non-goals**: calling the zerolag API (sign-in, usage and tokens included, which use sample data in this prototype); real model calls; persistence beyond the browser session; i18n; analytics.

**Anti-goals**
- Visual drift from the design board: heavy dark panels, neon, gradients, glassmorphism, AI mascots (guide §3, §7).
- Screens that read data directly from sample constants. That would make the later API swap a rewrite.
- Copying another product's branding. The design is zerolag's own.
- Anyone mistaking the prototype for live state. A small "Prototype" tag next to the logo says so (Claude's call; see §8).

## 3. Constraints

- Open source only. Stack and licences:
  - Next.js (MIT)
  - React (MIT)
  - TypeScript (Apache-2.0)
  - Tailwind CSS (MIT)
  - shadcn/ui (MIT, copied in) on Radix UI (MIT)
  - Geist font (OFL-1.1)
  - Lucide icons (ISC)
  - Motion / Framer Motion (MIT)
  - Zustand (MIT)
  - Playwright (Apache-2.0)
  - @axe-core/playwright (MPL-2.0)
- Node 22+ (the machine has 25), npm.
- Lives in this repo at `apps/studio`. It does not change `services/zerolag`.
- Nothing from imo or Something.

## 4. Approaches (decided)

| | Approach | Verdict |
|---|---|---|
| **A** | Real Next.js app in the guide's stack, filled with sample data behind a data seam | **Chosen** (user, 2026-11-27) |
| B | Throwaway HTML/CSS prototype | Rejected: Plan 2 would rebuild every screen |
| C | A shared artifact page | Rejected: not the app; rebuilt later |

## 5. Design

### 5.1 Tokens (`app/globals.css`, Tailwind theme)

Light (exactly guide §3):

| Token | Value |
|---|---|
| primary | `#7566D8` |
| primary-soft | `#F1EDFF` |
| background | `#FAFAF8` |
| surface | `#FFFFFF` |
| surface-muted | `#F7F7F5` |
| border | `#EAEAE6` |
| text | `#1F2027` |
| muted | `#687080` |
| success | `#169B61` |
| warning | `#C58A32` |
| danger | `#C65353` |

Dark (Claude's call, keeping the same hierarchy and AA contrast):

| Token | Value |
|---|---|
| primary | `#8B7FE8` |
| primary-soft | `#2A2550` |
| background | `#141416` |
| surface | `#1B1B1F` |
| surface-muted | `#202025` |
| border | `#2C2C33` |
| text | `#ECECEE` |
| muted | `#9A9AA6` |
| success | `#3DBE86` |
| warning | `#D9A24E` |
| danger | `#E07070` |

- **Type:** Geist Sans (Inter fallback). H1 36/600, H2 28/600, H3 20/600, Body 15/400 (14–16), Small 13, Caption 12. Line height 1.5 for body.
- **Radii:** cards 14, inputs 12, buttons 10.
- **Spacing:** a 4 px scale. Main padding 32 desktop, 24 tablet, 16 mobile. Section gap 24–32. Card padding 16–20.
- **Shadows:** one soft "floating" shadow, used only for popovers, menus and sheets.
- **Motion:** 150–220 ms with ease-out. Everything respects `prefers-reduced-motion`.
- **Theme:** follows the system setting by default. Settings can override it (Light / Dark / System), stored in localStorage. There is no flash on load.

**Token additions** (added in Task 2 to meet WCAG contrast; the base tokens above are unchanged):

- `--input`: control boundary (inputs, unchecked checkbox/radio, switch track), at least 3:1 on background and surface. Light `#7d8595`, dark `#7a7a86`. `--border` stays for decorative edges.
- `--primary-solid` (`#7566d8` in both themes) and `--primary-solid-hover` (88% toward black): every primary fill. `--primary` stays for text, links, rings and icons.
- `--primary-foreground`: white in both themes, on primary fills.
- `--danger-solid` (`--danger` 70% toward black) and `--danger-solid-hover`, with `--danger-foreground` white: destructive fills, at least 4.5:1.
- `--primary-ink`: primary mixed 70% with text, for small text on `--primary-soft` (the Prototype tag).

### 5.2 Layout and navigation (guide §4)

- **Global sidebar** (240 px; collapsed 68 px; drawer on mobile):
  - logo "zerolag Agent Studio" with a small "Prototype" tag
  - workspace switcher showing the single workspace's name (from onboarding; default "Aankit's workspace"), built as a menu with one entry and "Teams — coming later" disabled
  - **New agent**
  - Agents, Templates, Integrations
  - divider
  - Usage, Settings
  - user menu at the bottom (profile, theme, sign out)
  - a collapse toggle, whose state is remembered
- **Agent pages** keep the global sidebar. Inside the content area they show a header (back to Agents, agent name, status chip, share/more, **Test** and **Deploy** buttons) and the agent tab bar: Overview · Test · Knowledge · Tools · Browser · Skills · Memory · Schedule · Activity · Versions · Deploy. The tab bar scrolls horizontally on narrow screens.
- **Opening an agent:** it lands on Overview, or on the last tab visited for that agent (kept in the Zustand session store).
- **Back links:** deep views show a back-to-Agents link.

### 5.3 Routes and screens

| Route | Screen | Source in design |
|---|---|---|
| `/` | **Landing page** (public), per the second board. A top nav has the logo, then Product ▾ / Solutions ▾ / Resources ▾ dropdowns (links to sections of this page), Pricing (goes to a short "Free during the preview" section), **Log in** (secondary) and **Get started →** (primary). The hero has a "✦ Build • Automate • Deploy" pill; H1 "Build, customize and deploy **AI agents** in minutes" with "AI agents" in primary; subtext "A conversational platform to create intelligent agents with knowledge, tools, browser use, memory and scheduling."; **Get started free →** (to `/sign-up`) and **Watch demo · 2 min** (opens a modal with a placeholder). On the right is a live preview of the app (the sidebar plus a creation-chat snippet ending in a "Customer Support Agent · Ready · View agent" card), built from the real components, scaled down and not interactive. Below: a capability strip (Knowledge · Use your data, Tools · Connect anything, Browser Use · Act on websites, Skills · Reusable capabilities, Memory · Stay in context, Scheduler · Run automatically), and a soft lavender wave motif drawn in SVG with CSS variables. | second board (top) |
| `/sign-in` | **Welcome back**: split layout. Left panel: logo, wave motif, "Build AI agents that work for you" and 4 ticks (Connect your knowledge, Use tools and browse the web, Automate with schedules, Deploy in minutes). Right panel: "Welcome back" / "Sign in to your zerolag Agent Studio account", **Continue with Google**, **Continue with GitHub**, "or", Email, Password (show/hide eye), "Forgot password?", **Sign in**, "Don't have an account? Sign up". The left panel hides on mobile. In the prototype, every sign-in path goes to `/home`. | second board |
| `/sign-up` | **Create your account**: the same split layout. Left: "Get started with zerolag Agent Studio" and ticks (Create your first agent in minutes, No credit card required, Free tier to explore). Right: Google/GitHub buttons, Full name, Work email, Password, **Create account**, and the Terms/Privacy line. It goes to `/onboarding`. | second board |
| `/onboarding` | **Onboarding**, a 3-step stepper: Workspace → Use case → Finish. Step 1 "Create your workspace": Workspace name, plus Workspace URL shown as a read-only preview `<slug>.zerolag.app` derived from the name (one workspace only; this is just a preview), then **Create workspace →**. Step 2 "What will you build first?": the 4 use-case cards from the templates, single select, with a "Skip" option. Step 3 "You're all set": a summary and **Go to your workspace** (to `/home`, with the composer pre-filled from the chosen use case). The name entered becomes the workspace name in the sidebar switcher (user, 2026-11-27). | second board |
| `/home` | **Workspace / Home**: eyebrow "AGENT BUILDER", H1 "Build intelligent agents for your business", supporting line, large composer with Attach · Knowledge · Tools · Browser · Skills · Schedule chips, "Get started with a template" (4 cards + View all), Recent agents list (name, status, last updated) | board 1, guide screen 1 |
| `/agents` | Agents list: search, status filter, cards or rows with status chip and last updated; empty state | guide §4 |
| `/agents/new` | **Creation conversation**: back + "New agent" header; user and assistant messages; checklist summary; question cards (radio options, "I'll explain later", skip); composer at the bottom. When the scripted conversation completes, the **PRD side panel** opens (§5.4), then **Build progress** (§5.5) | board 2, guide screens 2–3 |
| `/agents/[id]` | **Overview / Capabilities**: description, status, 6 capability cards (count or state + status chip, each linking to its tab), Recent activity, Version | board 3, guide screen 4 |
| `/agents/[id]/test` | **Testing playground**: test-session banner, chat, expandable tool-execution rows collapsed by default, citations, latency per reply, "Ask the builder to change this" action, follow-up composer | board 4, guide screen 5 |
| `/agents/[id]/knowledge` | **Knowledge**: "Knowledge sources" list (file/website icon, name, size·pages or pages·sync cadence, state chip Indexed/Processing/Syncing/Failed/Needs attention, ⋯ menu with Re-sync and Remove), **Add source** dialog (upload file / website / connected source), retrieval settings (citations on/off, top-k), empty state | board 5, guide screen 6 |
| `/agents/[id]/tools` | **Tools**: connected tools with health and last used; "Add tool" opening a searchable catalog sheet; per-tool permission scopes; Disconnect/Reconnect; secrets shown as `••••` after save | guide screen 7 |
| `/agents/[id]/browser` | **Browser use**: enable toggle, allowed domains, credential references, download/upload permissions, screenshot/trace settings, approval-gate list, recent runs | guide screen 8 |
| `/agents/[id]/skills` | **Skills**: list (name, description, version, status), skill editor sheet (instructions, inputs/outputs, tool dependencies), enable/disable, test | guide screen 9 |
| `/agents/[id]/memory` | **Memory**: policy and scope, conversation vs persistent, user vs agent memory, review/edit/delete entries, retention setting | guide screen 10 |
| `/agents/[id]/schedule` | **Scheduler**: schedules with a human-readable summary, timezone always shown, next/previous run, enable/pause/edit, history, failure handling | guide screen 11 |
| `/agents/[id]/activity` | **Activity**: runs, tool and browser actions, schedules, errors and retries, with timestamps and durations, filters, expandable rows | guide screen 12 |
| `/agents/[id]/versions` | **Versions**: version id, change summary, author/source, created, Restore with a confirm dialog | guide screen 12 |
| `/agents/[id]/deploy` | **Deploy**: status card ("Published and live", last updated, deployed version, Update deployment, Roll back); "Use your agent" tabs **API / MCP / A2A** (user's choice) with endpoint + copy button + snippet (curl; MCP client config JSON; A2A agent-card URL); authentication guidance (secrets never shown); metrics (Conversations, Avg response time, Error rate) | board 6, guide screen 13 |
| `/templates` | Template gallery: starter prompts grouped by use case; "Use template" opens `/` with the composer filled | sidebar |
| `/integrations` | Integrations catalog: searchable grid (Gmail, Slack, Shopify, Notion, Postgres, Webhook, MCP server…) with Connect state | sidebar, guide screen 7 |
| `/usage` | Usage: today's spend vs daily cap (progress bar), 7-day chart, per-model and per-agent breakdown | sidebar |
| `/settings` | Settings: Profile, **Model tokens** (list, create showing the token once, revoke with confirm), Appearance (theme), API endpoint info | sidebar |
| `*` | 404 in the same style | — |

**Deploy metrics.** The board shows "98% resolution rate". That needs end-user feedback, which comes later, so the prototype shows **Error rate** instead (Claude's call). The other two cards match the board.

### 5.4 PRD side panel (user's choice)

- **Opening.** The panel opens from the right when the scripted conversation reaches "Here's the plan". On desktop it is about 44% wide and the chat stays visible. On tablet it is an overlay sheet; on mobile, a full-screen sheet.
- **Content.** The compact PRD from the Level 1 design §5.3: name, job, template ("Chat agent" or "One-shot tool"), input, output, rules, not doing, tone, examples (each with its checks), and model tier with its one-line reason ("Fast and low-cost — a short, single-purpose job").
- **Actions.** **Approve** (primary) and **Request changes**. Request changes focuses the chat composer with "What should change?". Approve closes the panel and starts Build progress.
- **Versions.** A "v1" chip. Requesting a change in the script produces a "v2" with a diff highlight.

### 5.5 Build progress (guide screen 3)

A card in the conversation lists these stages:

1. Understanding requirements
2. Writing the agent's instructions
3. Creating test cases
4. Running checks
5. Packaging the agent

Each stage shows Waiting / In progress / Completed / Needs attention / Failed, with an icon and text, never colour alone. Sample timing walks through the stages; there are no percentages. When all are complete: "Your agent is ready to test" with **Open agent** and **Test it** buttons.

### 5.6 Components (`components/ui` + `components/studio`)

- **shadcn-based**, restyled to the tokens: Button (primary, secondary, tertiary, destructive), Input, Textarea, Select, Switch, Checkbox, RadioGroup, Tabs, Dialog, Sheet, DropdownMenu, Tooltip, Toast, Badge, Skeleton, Separator, ScrollArea.
- **Studio:**
  - Sidebar, WorkspaceSwitcher, UserMenu
  - AgentHeader, AgentTabs
  - Composer: autosizing, Enter to send, Shift+Enter for a newline, chips, attach, disabled while streaming
  - Message (user / assistant, streaming text)
  - QuestionCard, ChecklistSummary, BuildProgress, PrdPanel
  - CapabilityCard, StatusChip (text + dot)
  - SourceRow, ToolRow, ToolExecution (collapsible)
  - CodeSnippet (copy button), MetricCard, EmptyState, PageHeader

### 5.7 Data seam

- `lib/data/types.ts`: domain types (Agent, KnowledgeSource, Tool, Skill, MemoryEntry, Schedule, Run, Version, Deployment, Template, Integration, UsageSummary, ModelToken, Prd).
- `lib/data/*.ts`: async functions such as `listAgents()`, `getAgent(id)`, `listSources(agentId)`, `addSource(...)` and `createToken(name)`.
  - Today they return clones of `lib/sample/*.ts`, after a small simulated delay so loading states and skeletons are exercised.
  - Mutations update an in-memory session store (Zustand).
- Screens and components import only from `lib/data`.
- `lib/sample/script.ts` holds the scripted creation conversation and the test-playground replies. The streaming effect is simulated: tokens are revealed over time.
- The sample data matches the board: Customer Support Agent, Product Documentation.pdf (4.2 MB, 124 pages), help.acme.com, Returns & Refund Policy.pdf, and so on.

### 5.8 Testing

- **Typecheck and lint:** `tsc --noEmit` and `next lint`.
- **Playwright smoke tests** at desktop (1440×900), tablet (834×1112) and mobile (390×844):
  - every route renders without console errors
  - the main flow works: home → composer → conversation → answer question → PRD panel → Approve → build progress completes → Open agent → Overview → Test (send a message, expand the tool row) → Knowledge (add a website) → Deploy (switch API/MCP/A2A, copy) → Settings (create a token, shown once; revoke)
  - the theme toggle switches and persists
  - keyboard: Tab reaches the composer and Enter sends
- **Axe** accessibility check on every route, in light and dark: no serious or critical violations.
- **Screenshots** of every route, saved as test artifacts for visual review against the board.

### 5.9 Running it

- `apps/studio`: `npm install`, `npm run dev` (port 3000), `npm run build && npm start`, `npm test` (Playwright).
- Docker: a `studio` service in `docker-compose.yml` (multi-stage Node build, non-root, port 3000). `docker compose up -d --build` serves it at `http://localhost:3000` beside the API on 8000.
- README: a "zerolag Agent Studio (UI prototype)" section.

## 6. Decided calls (Claude; correct any)

- A "Prototype" tag sits next to the logo while data is sample data. It is removed when real data lands.
- Templates are starter prompts that fill the composer.
- Sign-in, sign-up and onboarding follow the second board but don't authenticate or create anything server-side in the prototype; Google/GitHub buttons go through the same path as the form. Landing nav dropdowns link to page sections; Pricing shows "Free during the preview" rather than invented prices.
- Usage and Settings use sample data in the prototype, even though the API exists. This keeps the prototype consistent; the swap to the API happens in the plan that wires them.
- Dark-theme token values as in §5.1.
- Deploy shows Error rate instead of Resolution rate.
- The creation script, sample agents and sample sources match the board's content.

### Answers to the builder check (Claude's calls)

1. **Types.** Prototype types are invented, but they follow what already exists:
   - `ModelToken` mirrors `GET /api/model-tokens` (`id, name, purpose, prefix, created_at, last_used_at, revoked_at`).
   - `UsageSummary` mirrors `GET /api/usage/today` (`spent_usd, cap_usd, remaining_usd, resets_at`).
   - `Model` mirrors `GET /api/models`.
   - `Prd` mirrors the Level 1 design §5.3 fields.
   - Agent, Run, Version, Deployment, Tool and the rest follow the Level 1 design. Later plans may reshape them behind the seam.
2. **Creation routes.** `/agents/new` creates a draft id and redirects to `/agents/new/[draftId]`. The draft's conversation, PRD and build state live in the Zustand store, persisted to `sessionStorage`, so a refresh mid-flow keeps the conversation. Approving and finishing the build turns the draft into a new agent in the store, which then appears under Agents.
3. **Sample agents** (in this order):

   | Agent | Status | Deployment |
   |---|---|---|
   | Customer Support Agent | Active | deployed |
   | Research Assistant | Draft | none (the "not deployed yet" empty state) |
   | Lead Qualifier | Needs attention (a failed check) | none |
   | Daily Report Bot | Paused | deployed |

   Agents created in the session are added on top.
4. **The script is linear, with light matching.**
   - The home request text becomes the first user message, and the draft is titled from it.
   - Keywords pick one of four scripts: support, research, sales/leads, reports. Anything else gets a generic script.
   - Question cards accept a click or free text. Free text is acknowledged and the script moves on.
   - Playwright drives the support script.
5. **Deploy** has API / MCP / A2A only. Chat widget and SDK are dropped (user's choice).
6. **Branding.**
   - Product name: "zerolag Agent Studio".
   - Workspace: "Aankit's workspace" in place of "Acme Workspace".
   - Logo: a simple lavender asterisk-style mark in SVG, drawn in-house, echoing the board's glyph.
7. **Bell and share are working.** The bell opens a notifications popover with sample items. Share copies the agent's link and shows a toast.

## 7. Left to the builder

File layout inside `apps/studio` (App Router conventions), component internals, chart implementation for Usage (a simple SVG; no chart library needed), Playwright project setup, exact copy for empty states (guide §10 voice).
