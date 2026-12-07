import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));

import { PreviewUserLine } from "@/components/studio/project-test";
import { deploySnippets } from "@/components/studio/deploy-snippets";
import { clearPreviewMemory } from "@/lib/data/preview";

const e = { rest: "http://x/agents/a/v1/runs", mcp: "http://x/agents/a/mcp", a2aCard: "http://x/c", a2a: "http://x/a2a" };

afterEach(() => vi.unstubAllGlobals());

describe("the Test tab's user line", () => {
  it("shows the user and the Clear memory button when the plan has memory", () => {
    const out = renderToStaticMarkup(createElement(PreviewUserLine, { projectId: "p1", onCleared: () => {} }));
    expect(out).toContain("Testing as user “preview”.");
    expect(out).toContain("Clear memory");
  });
});

describe("clearPreviewMemory", () => {
  it("calls DELETE on the project's preview memory", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    await clearPreviewMemory("p 1");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/projects/p%201/preview/memory");
    expect(fetchMock.mock.calls[0][1].method).toBe("DELETE");
  });
});

describe("deploySnippets with memory", () => {
  it("adds an X-User-Id header to the REST snippet only for memory agents", () => {
    expect(deploySnippets("a", e, { memory: true }).rest).toContain('-H "X-User-Id: user-123"');
    expect(deploySnippets("a", e).rest).not.toContain("X-User-Id");
  });
});
