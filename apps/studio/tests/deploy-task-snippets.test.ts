import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { deploySnippets, taskSnippets, VERIFY_SNIPPET } from "@/components/studio/deploy-snippets";

const e = {
  rest: "http://x.test/agents/a-1/v1/runs",
  mcp: "http://x.test/agents/a-1/mcp",
  a2aCard: "http://x.test/agents/a-1/.well-known/agent-card.json",
  a2a: "http://x.test/agents/a-1/a2a",
};

describe("task agent snippets", () => {
  const s = taskSnippets(e);
  it("starts, polls, streams and cancels against the agent's public URL", () => {
    expect(s.startResearch).toContain("curl -X POST http://x.test/agents/a-1/v1/tasks");
    expect(s.startResearch).toContain('"input"');
    expect(s.startBatch).toContain('"items"');
    expect(s.poll).toContain("http://x.test/agents/a-1/v1/tasks/TASK_ID");
    expect(s.stream).toContain("/v1/tasks/TASK_ID/events");
    expect(s.stream).toContain("Last-Event-ID");
    expect(s.cancel).toContain("-X POST http://x.test/agents/a-1/v1/tasks/TASK_ID/cancel");
  });
  it("names the key by its variable, never the key", () => {
    for (const c of [s.startResearch, s.startBatch, s.poll, s.stream, s.cancel]) {
      expect(c).toContain("Authorization: Bearer $AGENT_API_KEY");
    }
  });
  it("leaves the chat snippets alone", () => {
    expect(deploySnippets("a-1", e).rest).toContain("/v1/runs");
  });
  it("the verify snippet is the template README's, line for line", () => {
    const readme = readFileSync(resolve(__dirname, "../../../templates/task/skeleton/README.md.j2"), "utf8");
    expect(readme).toContain("```python\n" + VERIFY_SNIPPET + "\n```");
  });
});
