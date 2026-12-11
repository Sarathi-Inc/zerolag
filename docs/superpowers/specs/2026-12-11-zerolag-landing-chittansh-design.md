# Zerolag landing page: dependable AI employees, a Chittansh AI project

Date: 2026-12-11. Status: approved by the user through four reviewed drafts and "move this page to
actual product".

## Intent

Zerolag's public page (`/` in the Studio) still sells a builder ("Build, customize and deploy AI
employees in minutes"). The positioning work of 2026-12-11 settled a different promise: people can't
hand work to AI and stop checking it; Zerolag gives them AI employees that prove every change on their
own work before it goes live and improve only with their approval. Competitors (OpenCompany, Hermes,
OpenClaw) now say "self-improving AI employees", so proof is what sets Zerolag apart.

Zerolag is a hobby project of the user's company, Chittansh AI, and will live at
zerolag.chittansh.com. The page must read as part of Chittansh while keeping its own calm look.
Audience: senior leaders and product managers at large tech companies.

## The design

The visual source of truth is the approved draft:
`docs/superpowers/specs/assets/2026-12-11-landing-draft.html` (published privately as
https://claude.ai/artifact/5nwpKNjYomdVMiL6RPYDhX, version 4). Port it faithfully: same copy, sections,
order, colours, type and motion.

Message (fixed):
- Headline: "Work you can hand over and stop checking."
- Lead: "Self-evolving AI employees that prove every change on your own work before it goes live, and
  get better only with your approval."
- Badge: Tested · Improving · Yours.

Sections, top to bottom: Chittansh strip ("Zerolag is a Chittansh AI project · Own your
intelligence →", links to chittansh.com) · nav · hero (rotating "rebus" line, example team view
with a typing ask box) · Ask → Know → Do → Own ladder · learning loop band (5 steps lighting parts of
an example improvement proposal) · four promises (Tested, Improving, Always on, Yours) · comparison
("Others improve. Zerolag proves it.") · ownership ("Anyone can rent the model. Only you own the
work.", layers + API/MCP/A2A tabs) · questions leaders ask · indigo closing band with dot field ·
footer with the Chittansh logo block and "© 2026 Chittansh AI Solutions Pvt Ltd."

Look: Meta Muse calm (off-white, near-black, generous space, pill buttons) plus Chittansh brand:
indigo #3b30e6, saffron #ff8a00, deep ink #0e1630, the ring-and-piece mark in buttons, the strip,
the Own step and the closing band. Manrope for text, Libre Baskerville italic for accent words,
JetBrains Mono for data.

## Decisions for the product version

- Links: "Get started" → `/sign-up`, "Sign in" → `/sign-in`; GitHub →
  https://github.com/Sarathi-Inc/zerolag; Chittansh → https://chittansh.com; "Book a call with the
  founders" → https://cal.com/sirisha-pudota/intro. In-page links stay `#…` anchors.
- Theme follows the Studio's `next-themes` class (`.dark` on `<html>`), not `prefers-color-scheme`.
- Styles are scoped under one wrapper class so nothing leaks into the Studio app.
- Fonts through `next/font/google` (self-hosted at build; all three are OFL).
- Accessibility: no serious or critical axe violations in light and dark. Where the draft's greys or
  sky blue fall below 4.5:1 on small text, darken them; headings keep a proper order.
- Motion: everything readable at rest; rotations, typing, the loop stepper, the ladder rise and the dot
  field stop under `prefers-reduced-motion`.
- The old landing components (capability strip, how it works, pricing note, runs on its own, app
  preview, deploy preview, demo dialog) are removed; the landing e2e tests are rewritten for the new
  page.
- Deploy: the Studio's base URL (used for app-connection callbacks) becomes a Coolify variable so the
  switch to zerolag.chittansh.com is a setting, not a code change.

## Approaches considered

1. **Port the draft's CSS as one scoped stylesheet, components per section (chosen).** Faithful to
   the approved draft, quick, and the scope class keeps it isolated.
2. Rewrite every rule as Tailwind utilities. Matches the Studio's other screens but risks drifting
   from the approved look and costs far more for a marketing page.
3. Serve the draft HTML as a static file. Fastest, but loses theme sync, Next links and fonts, and
   splits the page from the app's tests.

## Non-goals

- No new product features. Copy that runs ahead of the product (the team health view, the improver
  starting by itself, testing a new model) stays as an illustration, labelled "Example workspace".
- No pricing, no sign-up changes, no analytics.

## Left to the builder

Component boundaries, which parts are client components, exact test cases.
