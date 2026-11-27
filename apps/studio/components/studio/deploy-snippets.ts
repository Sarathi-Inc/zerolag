import type { Endpoints } from "@/lib/data";

/** Snippets name the key by this environment variable; the real key is never in them. */
export const KEY_VAR = "AGENT_API_KEY";

/** Copyable ways to call a deployed agent: REST with curl, an MCP client config, the A2A card. */
export function deploySnippets(slug: string, e: Endpoints) {
  return {
    rest:
      `curl -X POST ${e.rest} \\\n` +
      `  -H "Authorization: Bearer $${KEY_VAR}" \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"input": "Hello"}'`,
    // Streamable HTTP; `${VAR}` is expanded from the environment by MCP clients that support it.
    mcp: JSON.stringify(
      { mcpServers: { [slug]: { type: "http", url: e.mcp, headers: { Authorization: `Bearer \${${KEY_VAR}}` } } } },
      null,
      2,
    ),
    // The card is public: other agents read it to discover this one.
    a2aCard: `curl ${e.a2aCard}`,
  };
}
