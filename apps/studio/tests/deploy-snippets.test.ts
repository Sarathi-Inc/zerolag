import { describe, expect, it } from "vitest";
import { deploySnippets, KEY_VAR } from "@/components/studio/deploy-snippets";
import type { Endpoints } from "@/lib/data";

const base = "http://localhost:8000/agents/faq-bot";
const endpoints: Endpoints = {
  rest: `${base}/v1/runs`,
  mcp: `${base}/mcp`,
  a2aCard: `${base}/.well-known/agent-card.json`,
  a2a: `${base}/a2a`,
};

describe("deploySnippets", () => {
  const s = deploySnippets("faq-bot", endpoints);

  it("posts an input to the REST endpoint with the key from the environment", () => {
    expect(s.rest).toBe(
      `curl -X POST ${base}/v1/runs \\\n` +
        `  -H "Authorization: Bearer $${KEY_VAR}" \\\n` +
        `  -H "Content-Type: application/json" \\\n` +
        `  -d '{"input": "Hello"}'`,
    );
  });

  it("is an MCP client config naming the agent, over streamable HTTP", () => {
    expect(JSON.parse(s.mcp)).toEqual({
      mcpServers: {
        "faq-bot": { type: "http", url: `${base}/mcp`, headers: { Authorization: `Bearer \${${KEY_VAR}}` } },
      },
    });
  });

  it("fetches the public A2A card without a key", () => {
    expect(s.a2aCard).toBe(`curl ${base}/.well-known/agent-card.json`);
  });

  it("never holds a real key", () => {
    for (const code of Object.values(s)) expect(code).not.toMatch(/Bearer [A-Za-z0-9_-]{20,}/);
  });
});
