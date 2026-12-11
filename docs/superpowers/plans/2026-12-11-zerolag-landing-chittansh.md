# Zerolag Landing (Chittansh) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Studio's public landing page (`/`) with the approved "Work you can hand over and stop checking" page, presented as a Chittansh AI project.

**Architecture:** One scoped stylesheet (`components/landing/landing.css`, every rule under `.zl-landing`) ported from the approved draft; one server component per section in `components/landing/`; small client components only for the moving parts (nav hairline, rebus, typing ask box, ladder rise, loop stepper, model swap, code tabs, dot field). Fonts via `next/font/google`, exposed as CSS variables on the wrapper. Theme follows `next-themes` (`.dark` on `<html>`).

**Tech Stack:** Next.js 16 / React 19, Tailwind 4 (not used for the landing rules), Playwright e2e with axe, vitest.

**Spec:** `docs/superpowers/specs/2026-12-11-zerolag-landing-chittansh-design.md`
**Visual source of truth:** `docs/superpowers/specs/assets/2026-12-11-landing-draft.html`

## Global Constraints
- Read `apps/studio/AGENTS.md` first (this Next.js differs from training data; docs in `node_modules/next/dist/docs/`).
- Studio commands need `PATH=/opt/homebrew/opt/node@24/bin:$PATH` (shell Node 20 is too old).
- Copy, section order, colours, type and motion match the draft. Change copy only where this plan says.
- No new npm dependencies (`next/font/google` is built in). No `dangerouslySetInnerHTML`.
- All landing CSS is under `.zl-landing`; nothing in `app/globals.css` changes except removing landing-only rules that become unused (`.zl-step`, `.zl-live`, `.zl-grain`, `--deep*`, `--shadow-stage*`) if, and only if, nothing else uses them (grep first).
- Dark theme: the draft's `@media (prefers-color-scheme: dark)` and `[data-theme="dark"]` blocks become one `.dark .zl-landing { … }` block.
- The draft's artifact-only bits are dropped: `<meta name="claude:viewport-fit-sides">`, `body::before`, `env(safe-area-*)` paddings may stay or go (harmless), `<title>` moves to page `metadata`.
- External links open in a new tab with `rel="noopener noreferrer"`.
- Accessibility: e2e `expectNoA11yViolations` must pass in light and dark. Known draft issues to fix: `--ink-3` light `#86898e` → `#6c6f74`; `--sky` light `#0a78c2` → `#08679f`; the proposal card's `h4` part titles → `h3` (same look); make sure no text sits on a gradient with `color: transparent` without a fallback colour (keep the hero gradient but set `color` fallback via `@supports`).
- Reduced motion: every JS animation checks `matchMedia('(prefers-reduced-motion: reduce)')` and does nothing; the page reads fully at rest.

## Review Focus
1. Light and dark both correct: switch the Studio theme (`localStorage zl-theme`) and check every section; no colour stuck in one theme.
2. `/` at 390px, 834px and 1440px: no horizontal scroll; the team view, ladder, comparison table (scrolls inside its own box) and loop band stack cleanly.
3. Links: Get started → `/sign-up`, Sign in → `/sign-in`, GitHub, chittansh.com, cal.com in a new tab.
4. Nothing from `.zl-landing` leaks into Studio screens (sign-in, home).
5. Reduced motion: no intervals or rAF loops start.

---

### Task 1: Port the page

**Files:**
- Create: `apps/studio/components/landing/landing.css`, and section components (suggested: `parent-strip.tsx`, `site-nav.tsx` (rewrite), `hero.tsx` (rewrite), `team-preview.tsx`, `ladder.tsx`, `learning-loop.tsx`, `promises.tsx`, `compare.tsx`, `ownership.tsx`, `questions.tsx`, `closing.tsx`, `site-footer.tsx` (rewrite), `chittansh-mark.tsx` (ring + piece SVG, and the full lockup), plus client pieces as needed (e.g. `motion.tsx` or one file per moving part)).
- Modify: `apps/studio/app/page.tsx` (render the new page, import the CSS, page `metadata`: title "Zerolag", description "Work you can hand over and stop checking. Self-evolving AI employees, a Chittansh AI project.").
- Delete: `app-preview.tsx`, `capability-strip.tsx`, `demo-dialog.tsx`, `deploy-preview.tsx`, `how-it-works.tsx`, `pricing-note.tsx`, `runs-on-its-own.tsx` (grep for other importers first; `components/studio/logo.tsx` stays if used elsewhere).

- [ ] Step 1: Rewrite `apps/studio/e2e/landing.spec.ts` for the new page first (it will fail): headline text; lead text; badge "Tested", "Improving", "Yours"; nav `Get started` → `/sign-up` and `Sign in` → `/sign-in` (desktop); GitHub link href; Chittansh strip link to `https://chittansh.com`; sections `#ladder` (4 items), `#proof` (5 loop buttons; clicking step 4 lights the tests part), `#promises` (4), `#compare` (table with a "Zerolag" column header), `#own` (tabs API/MCP/A2A switch panels), `#faq` (5 details, first open); closing "Get started" → `/sign-up`, "Book a call with the founders" → cal.com; footer contains "© 2026 Chittansh AI Solutions Pvt Ltd."; no horizontal scroll; a11y light and dark; reduced motion: with `page.emulateMedia({ reducedMotion: 'reduce' })` the rebus text does not change after 4 s.
- [ ] Step 2: Port `landing.css` from the draft (scoped, `.dark` block, a11y colour fixes, fonts via `var(--font-…)` from `next/font`).
- [ ] Step 3: Build the section components (server by default) and the client pieces. IDs and anchors as in the draft (`#ladder`, `#proof`, `#promises`, `#compare`, `#own`, `#faq`); `#start` becomes unnecessary (CTAs go to `/sign-up`).
- [ ] Step 4: Wire `app/page.tsx`; delete the old components; remove unused landing rules from `globals.css` only if unused elsewhere.
- [ ] Step 5: Run `npm run lint`, `npm run typecheck`, `npm test`, and `npx playwright test e2e/landing.spec.ts` (all three projects). All pass.
- [ ] Step 6: Commit: `feat(studio): landing page for dependable AI employees, a Chittansh AI project`.

### Task 2: Studio address as a deploy setting

**Files:** `docker-compose.coolify.yml`, `README.md` ("Deploy on Coolify").

- [ ] Step 1: `ZEROLAG_STUDIO_BASE_URL: ${ZEROLAG_STUDIO_BASE_URL:-https://zerolag.apps.chittansh.com}` (default unchanged, so deploying this changes nothing until the variable is set).
- [ ] Step 2: README: list `ZEROLAG_STUDIO_BASE_URL` among the Coolify variables (the Studio's public address, used for app-connection callbacks) and note that the Studio can answer on several domains.
- [ ] Step 3: Commit: `chore(deploy): Studio address is a Coolify setting`.

### Task 3: Check and review
- [ ] `scripts/check ui` passes; landing e2e passes on desktop, tablet and mobile.
- [ ] Final review against the Review Focus list; fix findings; re-run the checks.
