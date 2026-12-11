import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Markdown } from "@/components/studio/markdown";
import { plainText } from "@/components/studio/rich-text";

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
    expect(out).not.toMatch(/<[^>]*onerror=/);
    expect(out).not.toContain("<b>");
  });

  it("images do not load", () => {
    const out = render("![chart](https://t.example/p.gif)");
    expect(out).not.toContain("<img");
    expect(out).toContain("chart");
    expect(out).toContain('href="https://t.example/p.gif"');
  });

  it("keeps single line breaks", () => {
    const out = render("Name: Ada\nEmail: a@b.example");
    expect(out).toMatch(/<p class="[^"]*whitespace-pre-line[^"]*">Name: Ada\nEmail: /);
  });

  it("shows HTML-like text literally", () => {
    const out = render("Use Vec<T> and a <b> c");
    expect(out).toContain("Vec&lt;T&gt;");
    expect(out).toContain("&lt;b&gt;");
    expect(out).not.toContain("<b>");
  });

  it("hides the footnotes label from sight", () => {
    const out = render("Hi[^1]\n\n[^1]: note");
    const m = /<h\d[^>]*>Footnotes<\/h\d>/.exec(out);
    expect(m?.[0]).toContain("sr-only");
  });

  it("mailto links do not open a new tab", () => {
    const out = render("[mail](mailto:a@b.example)");
    expect(out).toContain('href="mailto:a@b.example"');
    expect(out).not.toContain("target=");
    expect(out).toContain('rel="noopener noreferrer"');
  });

  it("plainText strips markdown markers for streaming", () => {
    expect(plainText("## Title\nsee [site](https://a.example) and `x`")).toBe("Title\nsee site and x");
  });
});
