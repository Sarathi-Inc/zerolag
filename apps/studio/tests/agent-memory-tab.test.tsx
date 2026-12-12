import { describe, expect, it, vi } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));

import { AgentMemoryView } from "@/components/studio/agent-memory";

describe("Setup's Remembers each of its users", () => {
  it("shows the plan's memory section and the three endpoints", () => {
    const out = renderToStaticMarkup(
      createElement(AgentMemoryView, { memory: { remember: ["Preferred name", "Open orders"], retentionDays: 90 } }),
    );
    expect(out).toContain("Remembers each of its users");
    expect(out).not.toContain(">Memory<");
    expect(out).toContain("Preferred name");
    expect(out).toContain("Open orders");
    expect(out).toContain("Kept for 90 days");
    expect(out).toContain("GET /v1/users/{user_id}/memory");
    expect(out).toContain("DELETE /v1/users/{user_id}/memory/{memory_id}");
    expect(out).toContain("DELETE /v1/users/{user_id}");
    expect(out).toContain("X-User-Id");
  });

  it("says the agent doesn't remember its users when the plan has no memory", () => {
    const out = renderToStaticMarkup(createElement(AgentMemoryView, { memory: null }));
    expect(out).toContain("This agent doesn&#x27;t remember its users. Ask the builder to add memory.");
    expect(out).not.toContain("/v1/users");
  });

  it("says memory is for chat agents on input-and-output and task agents", () => {
    for (const template of ["io", "task"]) {
      const out = renderToStaticMarkup(createElement(AgentMemoryView, { memory: null, template }));
      expect(out).toContain("Memory is for chat agents.");
      expect(out).not.toContain("Ask the builder to add memory");
    }
  });
});
