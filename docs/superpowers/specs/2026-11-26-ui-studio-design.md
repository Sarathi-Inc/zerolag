# Builder UI: the "Studio" look

**Date:** 2026-11-26. **Status:** proposed.

## Intent

The web app (`apps/builder-ui`) works but looks like an internal tool. The user wants it **premium: seamless, beautiful and clean**, fit for a very large, mostly non-technical audience. These people describe an agent, check what it may touch, switch it on, and watch it work. The agents send email and read files, so the app must feel **calm and trustworthy**, never flashy.

The user chose:
- **A new look on the same screens and flow** (option A). Reworking the flows (B) may come later, on top of this.
- **The "Studio" direction** from the mockups (`.superpowers/brainstorm/…/visual-direction.html`): soft stone surfaces, a deep green-ink, serif page titles, and calm, tactile rows.

## Goals

- One design system (tokens, type, components) used by every screen, so every screen feels like the same product.
- All 13 screens restyled:
  - home/agents, an agent's page, an agent's chat;
  - builder start and a builder session;
  - runs and a run;
  - approvals, connections and their callback, knowledge, memory;
  - sign-in callback.
- A left sidebar replaces the seven top-bar links. On phones it becomes a top bar with a menu that slides in.
- Light and dark modes, both designed. The app follows the system setting, and a toggle in the sidebar overrides it (remembered per browser).
- A quality floor:
  - WCAG 2.2 AA contrast;
  - visible keyboard focus everywhere;
  - 44 px touch targets on phones;
  - works from 360 px wide up;
  - `prefers-reduced-motion` respected;
  - logical CSS properties (start/end), so a right-to-left language could follow.

## Non-goals

- No change to flows, routes, the API, or what each screen does. The labels stay as the docs use them (Agents, Build, Runs, Approvals, Connections, Knowledge, Memory).
- No marketing site, onboarding tour or illustrations.
- No internationalisation work beyond keeping layouts RTL-safe.

## Anti-goals (a failure even if it works)

- It looks like a template: identical cards with soft grey shadows, gradient washes, all-caps eyebrow labels, or `→` on every button.
- Motion for its own sake: entrance animations on every section, hover bounces.
- Anything that hides what an agent may do, or makes a destructive action (unpublish, reject, revoke) as easy to hit as a safe one.
- Fonts or icons loaded from a third party at runtime, or added under a non-open licence. The project rule is open source and self-hosted only.

## Approaches considered (how it's built)

1. **Plain CSS with design tokens, plus a few small in-repo React components** (*chosen*, the builder's call; the user handed over the how). This matches the app today: one stylesheet, no framework. It adds no build tooling, and the result is ours to keep consistent.
2. **Tailwind.** Fast to style, but it's a new build dependency, and every `className` in about 2,700 lines would be rewritten into utility strings. The consistency would have to come from discipline rather than components.
3. **A component library (Radix/shadcn, MUI).** Accessible building blocks, but a large dependency whose look we'd fight to make "Studio". Native `<dialog>` and `<details>` cover what we need.

## Design system

### Colour (tokens on `:root`, redefined for dark)

| Token | Light | Dark | Use |
|---|---|---|---|
| `--canvas` | `#F3F3EF` | `#141816` | page background |
| `--surface` | `#FBFBF8` | `#1B201D` | rows, panels, inputs |
| `--sunken` | `#E9EAE4` | `#101311` | sidebar, code blocks |
| `--line` | `#E2E3DC` | `#2A302C` | hairlines between rows (decorative) |
| `--line-strong` | `#7A8279` | `#6B746C` | the edges of inputs, selects and secondary buttons (≥ 3:1 on surface and canvas, WCAG 1.4.11) |
| `--ink` | `#1F2420` | `#E8ECE5` | text |
| `--muted` | `#626A62` | `#9EA69E` | secondary text (AA on canvas and surface) |
| `--primary` | `#1F2A24` | `#D5E3CF` | primary buttons, the active nav item |
| `--on-primary` | `#EEF2EC` | `#18201B` | text on primary |
| `--ok` / `--ok-bg` | `#2D5A2A` / `#DCE8D7` | `#A9D3A0` / `#1F3320` | On, passed, connected |
| `--wait` / `--wait-bg` | `#7A5418` / `#F2E5CF` | `#E8C485` / `#3A2C14` | waiting, pending |
| `--danger` / `--danger-bg` | `#8C2F2F` / `#F5DEDB` | `#F0A69E` / `#3D1C1A` | failed, destructive |
| `--focus` | `#3F6E4B` | `#A9D3A0` | focus ring |

A unit test computes the contrast ratio of every pair from the token file. Text pairs must reach 4.5:1. Control edges (`--line-strong`, `--focus`) must reach 3:1 against the surfaces they sit on. *(Builder's call, after review: input borders on `--line` measured 1.25:1, so controls get their own stronger edge, and the soft hairline stays for decoration only.)*

### Type

- **Source Serif 4** (OFL, variable) for page titles and the brand only: 30/36 on desktop, 26/32 on phones, weight 500.
- **Inter** (OFL, variable) for everything else:
  - body 15/1.55;
  - small 13/1.45;
  - section headings 17/1.35, weight 600;
  - tabular numbers in tables and counts.
- Both are self-hosted from npm packages (`@fontsource-variable/inter`, `@fontsource-variable/source-serif-4`), bundled at build time, with no runtime call to any font service.
- Monospace (YAML, JSON, IDs) is the system `ui-monospace`.

### Space, shape, depth

- **Spacing:** a 4 px base (4, 8, 12, 16, 24, 32, 48).
- **Corner radii by size:** 8 for inputs and buttons, 12 for rows and panels, 16 for dialogs. Status pills are fully round.
- **Depth:**
  - surfaces sit on the canvas with a 1 px `--line` ring and one soft 1 px lower edge;
  - dialogs and menus get the only real shadow;
  - no gradients except the agent marks.

### The one bold thing: agent marks

Each agent gets a generated mark, a 2-colour tile of its own, drawn from its ID: a hash picks a pair from a curated earthy palette (sage, clay, slate, ochre, stone, moss…) and one of a few angles. The same agent always looks the same, on every screen, in both modes. It appears in lists, page headers, runs, approvals and chat. It's decorative, so it's `aria-hidden` and the name is always shown beside it.

### Components (in `apps/builder-ui/components/`)

- **Structure:** `AppShell` (sidebar and mobile menu), `PageHeader` (title, description, actions).
- **Actions and inputs:** `Button` (primary, secondary, quiet, danger), `Field` (label, hint, error, for inputs, selects and textareas), `Tabs`.
- **Status:** `Status` (the pill: On, Paused, Waiting, Failed, Succeeded…, colour plus a word, never colour alone), `Toast` (it confirms with the action's own word: "Published", "Approved").
- **Content:** `List`/`Row` (mark, title, detail, trailing status or action), `Panel`, `CodeBlock` (YAML/JSON with copy).
- **States:** `EmptyState` (what to do next, one action), `Skeleton` (loading rows), `ConfirmDialog` (native `<dialog>`, for destructive actions, naming the thing and the effect).
- **Agent:** `AgentMark`.
- **Icons:** Lucide (`lucide-react`, ISC licence), at 16 and 20 px with a 1.75 stroke, only where they help scanning: nav, row actions, status.

### Motion

Only in answer to an action:
- a dialog or the mobile menu opens: 160 ms fade and 4 px rise;
- a toast arrives, and a row expands;
- buttons darken on press.

There are no entrance animations. Everything is instant under `prefers-reduced-motion`.

### Writing

- Sentence case and plain verbs.
- A button says what happens ("Publish", "Approve", "Connect Gmail").
- Empty screens say what to do ("No runs yet. Run an agent from its page.").
- Errors say what went wrong and how to fix it, without apologising.
- Existing wording that the docs quote stays.

## Layout

```
desktop ≥ 1024                                  phone < 768
┌──────────┬───────────────────────────────┐   ┌─────────────────────┐
│ ◧ Agent  │  Your agents        [ Build ] │   │ ☰  Agent Builder  ◧ │
│  Builder │  16 published · 3 waiting     │   ├─────────────────────┤
│          │  ┌─────────────────────────┐  │   │ Your agents         │
│ Agents   │  │ Describe a new agent…   │  │   │ ┌─────────────────┐ │
│ Build    │  └─────────────────────────┘  │   │ │ Describe…       │ │
│ Runs     │  ▣ Support triage       On    │   │ └─────────────────┘ │
│ Approvals│  ▣ Reply approval  2 waiting  │   │ ▣ Support triage On │
│ Connect… │  ▣ Weekly report        On    │   │ ▣ Reply appr.  2 ⏳ │
│ Knowledge│                               │   └─────────────────────┘
│ Memory   │                               │
│ ──────── │                               │
│ alice ◐  │                               │
└──────────┴───────────────────────────────┘
```

- The sidebar is 232 px. The content is left-aligned, up to 1,040 px wide; reading text is held to about 72 characters.
- The builder session (conversation and draft) and an agent's chat (conversation list and conversation) use the full width, as two panes. On phones they stack, with tabs.
- Tables (runs, knowledge) become rows of mark, title, detail and status, which also work on phones. Dense data, such as a run's steps, stays a table on desktop.

### The home screen and the sketch *(builder's call, after review)*

The sketch is taken literally only where the API already gives the data, so "no API change" holds:
- **Each agent's row:** its mark, name, version and when it was published, and by whom.
- **The waiting counts:** they come from the one approvals list the app already reads (`GET /v1/approvals`). That gives the summary line ("16 published, 3 waiting for approval"), "N waiting" on an agent's row, and the count on the sidebar's Approvals item.
- **No On/Paused pill on home.** Whether an agent's triggers are on takes a request per agent. That stays on the agent's page, as it is now.
- **The "Describe a new agent" box on home** is the builder's existing start: it opens `/builder` with the text filled in, and you still press Build there. It's one more way in, not a new flow.

### Destructive actions *(builder's call, after review)*

- **A `ConfirmDialog`** that names the thing and says what's lost, for what can't be undone and is rare:
  - unpublish (replacing today's inline step);
  - revoke a connection;
  - delete a trigger;
  - delete a memory, and "Forget all from this agent";
  - delete a knowledge source;
  - cancel a run.
- **No dialog for frequent or reversible actions** (reject an approval, pause a trigger): those get danger or quiet styling, set apart from the safe action, so they can't be hit by mistake.

## Building it (the order)

1. Tokens, fonts, base styles, and the components above, with a hidden `/design` page listing every component in both modes for review.
2. `AppShell` and the agents home.
3. An agent's page and the builder (the busiest screens).
4. Runs, a run, approvals.
5. Connections, knowledge, memory, the callbacks, the chat.
6. Checks: the existing unit tests (lib logic, unchanged) and new ones (contrast of every token pair, `AgentMark` determinism). Then a live pass in Chrome: every screen at 1440 and 390 px, light and dark, by keyboard only. Screenshots go in the PR.

Each step is its own commit. The whole thing is one PR, or two if it grows (system and shell, then the screens).

## Needs the user's OK

- Installing three npm packages: `@fontsource-variable/inter` (OFL-1.1), `@fontsource-variable/source-serif-4` (OFL-1.1) and `lucide-react` (ISC). All three are open, and bundled at build time and served by us.

## Left to the builder

- **Small details:** exact spacing within components, icon choice per action, the curated palette for agent marks, and how each screen's existing content maps onto rows and panels (keeping every field and action it has today).
- **Tests:** `vitest` covers logic. Visual review is by screenshots, with no visual-regression tooling added.
