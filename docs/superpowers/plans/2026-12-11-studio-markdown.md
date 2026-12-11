# Studio Markdown Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Render agent, AI employee and Assistant answers as safe GitHub-flavoured Markdown in the Studio.

**Architecture:** One `Markdown` component on `react-markdown` + `remark-gfm` with custom element renderers for links, images and code; `RichText` delegates to it; plain-text answer spots switch to it.

**Tech Stack:** Next.js 16 / React 19, Tailwind 4, vitest (`renderToStaticMarkup` like `tests/task-test.test.ts`).

**Spec:** `docs/superpowers/specs/2026-12-11-studio-markdown-design.md`

## Global Constraints
- Dependencies: `react-markdown` and `remark-gfm` only (both MIT). No `rehype-raw`, no `dangerouslySetInnerHTML`.
- Links only `http:`, `https:`, `mailto:`; `target="_blank" rel="noopener noreferrer"`. Other schemes → plain text.
- Images never load: render alt text plus a link to the URL (same scheme rule).
- Raw HTML in the text never becomes elements.
- Read `apps/studio/AGENTS.md` first (this Next.js differs from training data).
- Studio tests need `PATH=/opt/homebrew/opt/node@24/bin:$PATH` (shell Node 20.18 is too old).

## Review Focus
1. `[x](javascript:alert(1))`, `<a href="javascript:…">`, `<script>` and `<img src=x onerror=…>` in an answer → no element with that scheme or handler in the output.
2. `![alt](https://tracker.example/p.gif)` → no `<img>`; alt text and a link appear.
3. A wide 6-column table → wrapped in a horizontally scrollable container, not overflowing the chat.
4. A reply with only plain text and newlines (no Markdown) → still readable: line breaks kept (`remark-breaks` is NOT added; use paragraphs as Markdown defines; keep the existing `RichText` tests passing or update them to the new, equivalent markup).
5. Existing `tests/task-test.test.ts` RichText cases (headings, bare URLs as links, `javascript:` not a link) still hold — bare URLs must still become links (GFM autolinks).

---

### Task 1: Markdown component and wiring

**Files:**
- Create: `apps/studio/components/studio/markdown.tsx`
- Modify: `apps/studio/components/studio/rich-text.tsx` (`RichText` renders `<Markdown>`; keep `plainText`; the `links` prop may become a no-op — links are always on, safely)
- Modify: `apps/studio/components/studio/assistant/message-view.tsx` (the `result` case text and the default assistant-message case; user messages stay plain)
- Modify: `apps/studio/components/studio/project-test.tsx` (the two `reply.output` / `t.reply.output` paragraphs)
- Modify: `apps/studio/package.json`, `apps/studio/package-lock.json`
- Test: `apps/studio/tests/markdown.test.tsx` (new)

**Interfaces:**
- Produces: `export function Markdown({ text }: { text: string }): JSX.Element` — a `div` with the same outer classes RichText used (`flex flex-col gap-2`, 15px body).

- [ ] **Step 1: Install** `cd apps/studio && PATH=/opt/homebrew/opt/node@24/bin:$PATH npm install react-markdown remark-gfm` (updates package.json + lockfile).
- [ ] **Step 2: Write failing tests** in `tests/markdown.test.tsx` with `renderToStaticMarkup(createElement(Markdown, { text }))`:
  - `renders headings, emphasis, lists and code`: `"## Title\n\n**b** *i*\n\n1. one\n2. two\n\n- a\n  - nested\n\n\`x\`\n\n\`\`\`\ncode\n\`\`\`"` → contains `<h`, `<strong>b</strong>`, `<em>i</em>`, `<ol`, nested `<ul`, `<code>x</code>`, `<pre`.
  - `renders tables in a scroll container`: a 2-row GFM table → contains `<table` inside an element with `overflow-x-auto`.
  - `links open safely`: `[site](https://a.example)` → `href="https://a.example"`, `target="_blank"`, `rel="noopener noreferrer"`; bare `https://b.example/x` → linked.
  - `unsafe links are text`: `[x](javascript:alert(1))` and `[y](data:text/html,hi)` → output contains no `javascript:` / `data:` in any `href`.
  - `raw HTML never renders`: `<script>alert(1)</script><img src=x onerror=alert(1)><b>hi</b>` → output has no `<script`, no `<img`, no `onerror=` attribute, no `<b>`.
  - `images do not load`: `![chart](https://t.example/p.gif)` → no `<img`; contains `chart` and `href="https://t.example/p.gif"`.
- [ ] **Step 3: Run** `cd apps/studio && PATH=/opt/homebrew/opt/node@24/bin:$PATH npx vitest run tests/markdown.test.tsx` — FAIL (module missing).
- [ ] **Step 4: Implement** `Markdown` with `remarkPlugins={[remarkGfm]}`, `skipHtml`, a `urlTransform` that returns `""`/null for schemes other than http/https/mailto (relative URLs also refused), and `components` for `a` (safe check; unsafe → `<span>` of children), `img` (alt + safe link, never `<img>`), `table` (wrapped in `div.overflow-x-auto`), `code`/`pre`, headings, lists, blockquote, hr — styled with Studio tokens.
- [ ] **Step 5: Wire** `RichText` → `Markdown`; swap the answer spots listed in Files. Keep the user-message bubble plain.
- [ ] **Step 6: Run** the new test, `tests/task-test.test.ts`, then `PATH=/opt/homebrew/opt/node@24/bin:$PATH scripts/check ui` from the repo root — all pass (update old RichText expectations only where markup legitimately changed, keeping each case's intent).
- [ ] **Step 7: Commit** `feat(studio): render answers as safe Markdown`.
