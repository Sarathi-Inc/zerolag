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
export function deploySnippets(slug: string, e: Endpoints, opts: { memory?: boolean } = {}) {
  return {
    rest:
      `curl -X POST ${e.rest} \\\n` +
      `  -H "Authorization: Bearer $${KEY_VAR}" \\\n` +
      (opts.memory ? `  -H "X-User-Id: user-123" \\\n` : "") +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"input": "Hello"}'`,
    // Streamable HTTP; `${VAR}` is expanded from the environment by MCP clients that support it.
    mcp: JSON.stringify(
      {
        mcpServers: {
          [slug]: {
            type: "http",
            url: e.mcp,
            headers: { Authorization: `Bearer \${${KEY_VAR}}`, ...(opts.memory ? { "X-User-Id": "user-123" } : {}) },
          },
        },
      },
      null,
      2,
    ),
    // The card is public: other agents read it to discover this one.
    a2aCard: `curl ${e.a2aCard}`,
    a2a:
      `curl -X POST ${e.a2a} \\\n` +
      `  -H "Authorization: Bearer $${KEY_VAR}" \\\n` +
      (opts.memory ? `  -H "X-User-Id: user-123" \\\n` : "") +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '${JSON.stringify(A2A_SEND)}'`,
  };
}

/** The agent's own address: its REST endpoint is `<base>/v1/runs`, and a task agent also answers at `<base>/v1/tasks`. */
const baseOf = (e: Endpoints) => e.rest.replace(/\/v1\/runs$/, "");

/** Copyable ways to run tasks on a deployed long-running agent. `TASK_ID` is the id the start call answers with. */
export function taskSnippets(e: Endpoints) {
  const base = baseOf(e);
  const auth = `-H "Authorization: Bearer $${KEY_VAR}"`;
  return {
    startResearch:
      `curl -X POST ${base}/v1/tasks \\\n` +
      `  ${auth} \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"input": "Which open-source agent frameworks came out recently?"}'`,
    startBatch:
      `curl -X POST ${base}/v1/tasks \\\n` +
      `  ${auth} \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"items": ["first item", "second item"], "instruction": "What to do with each item"}'`,
    poll: `curl ${base}/v1/tasks/TASK_ID \\\n  ${auth}`,
    stream: `curl -N ${base}/v1/tasks/TASK_ID/events \\\n  ${auth} \\\n  -H "Last-Event-ID: 0"`,
    cancel: `curl -X POST ${base}/v1/tasks/TASK_ID/cancel \\\n  ${auth}`,
  };
}

/** Checks a webhook's Standard Webhooks signature. The same code as the agent package's README. */
export const VERIFY_SNIPPET = `import base64, hashlib, hmac, time

def verify(secret, headers, body):  # body: the raw bytes you received
    raw = secret.removeprefix("whsec_")
    key = base64.b64decode(raw + "=" * (-len(raw) % 4))
    stamp = headers["webhook-timestamp"]
    if abs(time.time() - int(stamp)) > 300:
        return False
    signed = f"{headers['webhook-id']}.{stamp}.".encode() + body
    good = "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(good, s) for s in headers["webhook-signature"].split())`;
