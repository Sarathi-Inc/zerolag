import type { Endpoints } from "@/lib/data";

/** Snippets name the key by this environment variable; the real key is never in them. */
export const KEY_VAR = "AGENT_API_KEY";
/** Deployed agent keys are `zla_` + a random token (services/zerolag/zerolag/runtime/deploy.py). */
export const KEY_PREFIX = "zla_";
/** How a key that was shown once is drawn afterwards. */
export const MASKED_KEY = `${KEY_PREFIX}••••••••`;

/** A2A `message/send` (JSON-RPC): one text message from a user. */
const A2A_SEND = {
  jsonrpc: "2.0",
  id: 1,
  method: "message/send",
  params: { message: { role: "user", messageId: "1", parts: [{ kind: "text", text: "Hello" }] } },
};

/** Copyable ways to call a deployed agent: REST with curl, an MCP client config, A2A (card and message/send). */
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
    a2a:
      `curl -X POST ${e.a2a} \\\n` +
      `  -H "Authorization: Bearer $${KEY_VAR}" \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '${JSON.stringify(A2A_SEND)}'`,
  };
}
