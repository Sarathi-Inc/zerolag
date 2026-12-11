import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Markdown } from "@/components/studio/markdown";

const render = (text: string) => renderToStaticMarkup(createElement(Markdown, { text }));

describe("Markdown", () => {
  it("renders headings, emphasis, lists and code", () => {
    const out = render("## Title\n\n**b** *i*\n\n1. one\n2. two\n\n- a\n  - nested\n\n`x`\n\n```\ncode\n```");
    expect(out).toContain("<h");
    expect(out).toContain("<strong>b</strong>");
    expect(out).toContain("<em>i</em>");
    expect(out).toContain("<ol");
    expect(out.match(/<ul/g)?.length).toBe(2);
    expect(out).toContain("<code>x</code>");
    expect(out).toContain("<pre");
  });

  it("renders tables in a scroll container", () => {
    const out = render("| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |");
    expect(out).toMatch(/overflow-x-auto[^>]*><table/);
  });

  it("links open safely", () => {
    const out = render("[site](https://a.example) and https://b.example/x");
    expect(out).toContain('href="https://a.example"');
    expect(out).toContain('target="_blank"');
    expect(out).toContain('rel="noopener noreferrer"');
    expect(out).toContain('href="https://b.example/x"');
  });

  it("unsafe links are text", () => {
    const out = render("[x](javascript:alert(1)) [y](data:text/html,hi)");
    expect(out).not.toMatch(/href="(javascript|data):/i);
    expect(out).toContain("x");
    expect(out).toContain("y");
  });

  it("raw HTML never renders", () => {
    const out = render("<script>alert(1)</script><img src=x onerror=alert(1)><b>hi</b>");
    expect(out).not.toContain("<script");
    expect(out).not.toContain("<img");
    expect(out).not.toContain("onerror=");
    expect(out).not.toContain("<b>");
  });

  it("images do not load", () => {
    const out = render("![chart](https://t.example/p.gif)");
    expect(out).not.toContain("<img");
    expect(out).toContain("chart");
    expect(out).toContain('href="https://t.example/p.gif"');
  });
});
