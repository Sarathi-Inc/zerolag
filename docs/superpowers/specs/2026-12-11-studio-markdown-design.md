# Studio: Markdown for answers — design

Date: 2026-12-11. Approved by the user in chat.

## Intent
Agent, AI employee and Assistant answers arrive as Markdown but the Studio shows most of them
as plain text (raw `**`, `##`, `|`), and the builder's own light renderer covers only
paragraphs, `- ` bullets and `**bold**`. Answers should read as formatted text everywhere.

## Approaches
- **Chosen: `react-markdown` + `remark-gfm`** (MIT, widely used): full GitHub-flavoured
  Markdown, no raw HTML by default, per-element renderers for safe links.
- Extend the hand-written `RichText`: tables, code and nested lists by hand is a parser of
  our own to maintain. Rejected.
- `marked` + `dangerouslySetInnerHTML` + a sanitiser: HTML injection surface for untrusted
  text. Rejected.

## Design
- One component, `Markdown` (`apps/studio/components/studio/markdown.tsx`): headings,
  bold/italic, ordered and bullet lists (nested), links, GFM tables (horizontal scroll when
  wide), inline code and fenced code blocks, blockquotes, horizontal rules, strikethrough.
- Safety (answers carry text from tools and web pages; untrusted):
  - raw HTML is never rendered (shown as text or dropped, never as elements);
  - links only for `http:`, `https:`, `mailto:`; they open in a new tab with
    `rel="noopener noreferrer"`; any other scheme renders as plain text;
  - images are never loaded: an image renders as its alt text plus a link to its URL
    (same scheme rule).
- `RichText` keeps its exported name and props and renders through `Markdown`, so the builder
  chat, task reports and existing callers get it. `plainText` stays for announcements.
- Swap plain text for `Markdown` in: Assistant / AI employee answers
  (`assistant/message-view.tsx` result and default assistant messages), agent replies in the
  Test tab (`project-test.tsx`, both places).
- While a reply is still streaming it stays plain text (existing `StreamingText` behaviour).
- Unchanged: the person's own messages, memory items, feedback and correction text.
- Styling with the Studio's existing tokens (`text-text`, `text-muted`, `bg-surface-muted`,
  `border-border`, `rounded-input`), 15px body text as today.

## Non-goals
Syntax highlighting, math, Mermaid, rendering images.
