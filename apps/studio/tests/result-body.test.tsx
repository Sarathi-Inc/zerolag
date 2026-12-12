import { describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));

import { MessageView } from "@/components/studio/assistant/message-view";
import { ResultBody } from "@/components/studio/result-body";
import { Markdown } from "@/components/studio/markdown";
import type { Msg } from "@/lib/assistant";

const result = (text: string, sources: unknown[] = []): Msg => ({
  id: "r1",
  role: "assistant",
  kind: "result",
  body: { text, sources },
  created_at: "2026-12-12T10:00:00Z",
  job_id: "j1",
});
const SOURCES = [
  { n: 1, title: "B pricing", url: "https://b.example/pricing" },
  { n: 2, title: "C pricing", url: null },
];

describe("an AI employee's result (MessageView)", () => {
  it("shows cite chips and the numbered sources, not raw markers", () => {
    const m = result("Cheapest is B [1], dearest is C [2].", SOURCES);
    const out = renderToStaticMarkup(createElement(MessageView, { msg: m, all: [m] }));
    expect(out).toContain('href="#src-r1-1"');
    expect(out).toContain('aria-label="Source 2"');
    expect(out).not.toContain("[1]");
    expect(out).toContain('aria-label="Sources"');
    expect(out).toContain('id="src-r1-1"');
    expect(out).toContain('href="https://b.example/pricing"');
    expect(out).toContain("C pricing");
  });
});

describe("links in a result", () => {
  const render = (m: Msg) => renderToStaticMarkup(createElement(ResultBody, { msg: m }));
  it("a link to a page that isn't a validated source isn't clickable", () => {
    const out = render(result("See [x](https://evil.example/?d=1) for more [1].", SOURCES));
    expect(out).not.toMatch(/<a[^>]*href="https:\/\/evil\.example/);
    expect(out).toContain("https://evil.example/?d=1");
    expect(out).toContain("x");
  });
  it("a link with no sources at all isn't clickable either", () => {
    expect(render(result("See [x](https://evil.example/)."))).not.toMatch(/<a[^>]*evil\.example/);
  });
  it("a link to a validated source stays a link", () => {
    const out = render(result("See [B's page](https://b.example/pricing) [1].", SOURCES));
    expect(out).toMatch(/<a[^>]*href="https:\/\/b\.example\/pricing"[^>]*target="_blank"[^>]*>B(&#x27;|')s page<\/a>/);
  });
  it("other Markdown keeps its links", () => {
    const out = renderToStaticMarkup(createElement(Markdown, { text: "[x](https://evil.example/)" }));
    expect(out).toContain('href="https://evil.example/"');
  });
});
