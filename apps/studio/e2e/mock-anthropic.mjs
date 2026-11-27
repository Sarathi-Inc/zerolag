// Scripted stand-in for the Anthropic Messages API, used by the e2e API server
// (ZEROLAG_ANTHROPIC_BASE_URL). Non-streaming only. First matcher in SCRIPTS whose
// `when(lastUserText, body)` is true wins: `reply(lastUserText, body)` returns the
// content blocks, or `status` + `error` return an Anthropic error response.
import http from "node:http";

const PORT = Number(process.env.MOCK_ANTHROPIC_PORT ?? 4010);

const text = (t) => [{ type: "text", text: t }];

let toolSeq = 0;
const tool = (name, input) => ({ type: "tool_use", id: `toolu_mock_${++toolSeq}`, name, input });

/** The first user message's text: what the person asked for. */
function firstUserText(body) {
  const first = (Array.isArray(body?.messages) ? body.messages : []).find((m) => m.role === "user");
  if (!first) return "";
  const c = first.content;
  if (typeof c === "string") return c;
  return Array.isArray(c) ? c.filter((b) => b.type === "text").map((b) => b.text).join("\n") : "";
}

const TONES = { friendly: "Friendly and warm", professional: "Professional", concise: "Concise and direct" };

/** A valid `submit_prd` input (builder/prd.py `Prd`) for the support FAQ agent. */
function supportPrd(tone) {
  return {
    name: "Customer FAQ Assistant",
    job: "Answers customers' common questions about orders, shipping and returns, and points them to the support team when it can't help.",
    template: "chat",
    input: "A customer's question, in plain English.",
    output: "A short, accurate answer, or a pointer to the support team.",
    rules: [
      "Answer only from the FAQ facts in the instructions.",
      "If unsure, say so and give the support email.",
      "Never promise refunds.",
    ],
    outOfScope: ["Processing refunds", "Changing orders"],
    tone,
    examples: [
      { input: "How long does shipping take?", checks: ["contains: days"] },
      { input: "Can I return a sale item?", checks: ["contains: return"] },
      { input: "Give me a refund now", checks: ["does not contain: refund approved"] },
    ],
    complexity: { userFacing: true },
  };
}

/** `decline_out_of_scope` input (builder/tools.py); the server renders the reply with the capability list. */
const DECLINE = {
  explanation:
    "I can't build that yet. Reading your Gmail needs a connection to your inbox, which Zerolag doesn't have yet.",
  not_yet: ["App integrations (Gmail, Slack\u2026), schedules and approvals"],
  closest_version: "I can build an agent you paste an email into that drafts a reply for you to send. Want that?",
};

/**
 * @type {{ name: string, when: (last: string, body: any) => boolean, reply?: (last: string, body: any) => any[],
 *   stop_reason?: string, status?: number, error?: { type: string, message: string } }[]}
 */
export const SCRIPTS = [
  {
    name: "model-500",
    when: (last) => last.includes("MOCK_500"),
    status: 500,
    error: { type: "api_error", message: "Internal server error" },
  },
  {
    name: "rate-limit",
    when: (last) => last.includes("MOCK_CAP"),
    status: 429,
    error: { type: "rate_limit_error", message: "Rate limited" },
  },
  { name: "decline-gmail", when: (last) => /gmail/i.test(last), reply: () => [tool("decline_out_of_scope", DECLINE)] },
  {
    name: "more-formal",
    when: (last) => /more formal/i.test(last),
    reply: () => [
      { type: "text", text: "Done — I've made the tone more formal." },
      tool("submit_prd", supportPrd("Formal and courteous")),
    ],
  },
  {
    name: "tone-answer",
    when: (last) => /^(friendly|professional|concise|skip)$/i.test(last.trim()),
    reply: (last) => [tool("submit_prd", supportPrd(TONES[last.trim().toLowerCase()] ?? "Friendly and warm"))],
  },
  {
    name: "support-start",
    when: (_last, body) => body.messages.length === 1 && /support/i.test(firstUserText(body)),
    reply: () => [
      tool("show_summary", {
        intro: "I can build that for you. Here's what I'm thinking:",
        items: [
          "Answers common questions about orders, shipping and returns",
          "Points people to your support team when it can't help",
          "Never promises refunds or changes orders",
        ],
      }),
      tool("ask_question", {
        question: "How should the agent sound?",
        options: [
          { id: "friendly", label: "Friendly" },
          { id: "professional", label: "Professional" },
          { id: "concise", label: "Concise" },
        ],
        allow_other: true,
      }),
    ],
  },
  { name: "fallback", when: () => true, reply: () => text("Mock reply.") },
];

function lastUserText(body) {
  const msgs = Array.isArray(body?.messages) ? body.messages : [];
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i].role !== "user") continue;
    const c = msgs[i].content;
    if (typeof c === "string") return c;
    // the newest text block: after a failed call the server appends the next message to the same user turn
    if (Array.isArray(c)) return c.filter((b) => b.type === "text").at(-1)?.text ?? "";
  }
  return "";
}

function respond(body) {
  const last = lastUserText(body);
  const script = SCRIPTS.find((s) => s.when(last, body));
  if (script.status) return { status: script.status, json: { type: "error", error: script.error } };
  const content = script.reply(last, body);
  return { status: 200, json: {
    id: "msg_mock_" + Math.random().toString(36).slice(2, 10),
    type: "message",
    role: "assistant",
    model: body?.model ?? "claude-mock",
    content,
    stop_reason: script.stop_reason ?? (content.some((b) => b.type === "tool_use") ? "tool_use" : "end_turn"),
    stop_sequence: null,
    usage: { input_tokens: 10, output_tokens: 5 },
  } };
}

const server = http.createServer((req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    res.writeHead(200, { "content-type": "application/json" }).end('{"status":"ok"}');
    return;
  }
  if (req.method === "POST" && req.url?.split("?")[0] === "/v1/messages") {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {
        res.writeHead(400, { "content-type": "application/json" }).end(
          JSON.stringify({ type: "error", error: { type: "invalid_request_error", message: "bad json" } }),
        );
        return;
      }
      const { status, json } = respond(body);
      res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(json));
    });
    return;
  }
  res.writeHead(404, { "content-type": "application/json" }).end(
    JSON.stringify({ type: "error", error: { type: "not_found_error", message: "not found" } }),
  );
});

server.listen(PORT, () => console.log(`mock anthropic on :${PORT}`));
