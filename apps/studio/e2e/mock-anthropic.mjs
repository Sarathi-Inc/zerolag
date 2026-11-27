// Scripted stand-in for the Anthropic Messages API, used by the e2e API server
// (ZEROLAG_ANTHROPIC_BASE_URL). Non-streaming only. Task 7 adds builder scripts
// by pushing entries onto SCRIPTS: first matcher whose `when(lastUserText, body)`
// is true wins; `reply(lastUserText, body)` returns the content blocks.
import http from "node:http";

const PORT = Number(process.env.MOCK_ANTHROPIC_PORT ?? 4010);

const text = (t) => [{ type: "text", text: t }];

/** @type {{ name: string, when: (last: string, body: any) => boolean, reply: (last: string, body: any) => any[] , stop_reason?: string }[]} */
export const SCRIPTS = [
  { name: "fallback", when: () => true, reply: () => text("Mock reply.") },
];

function lastUserText(body) {
  const msgs = Array.isArray(body?.messages) ? body.messages : [];
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i].role !== "user") continue;
    const c = msgs[i].content;
    if (typeof c === "string") return c;
    if (Array.isArray(c)) return c.filter((b) => b.type === "text").map((b) => b.text).join("\n");
  }
  return "";
}

function respond(body) {
  const last = lastUserText(body);
  const script = SCRIPTS.find((s) => s.when(last, body));
  const content = script.reply(last, body);
  return {
    id: "msg_mock_" + Math.random().toString(36).slice(2, 10),
    type: "message",
    role: "assistant",
    model: body?.model ?? "claude-mock",
    content,
    stop_reason: script.stop_reason ?? (content.some((b) => b.type === "tool_use") ? "tool_use" : "end_turn"),
    stop_sequence: null,
    usage: { input_tokens: 10, output_tokens: 5 },
  };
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
      res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify(respond(body)));
    });
    return;
  }
  res.writeHead(404, { "content-type": "application/json" }).end(
    JSON.stringify({ type: "error", error: { type: "not_found_error", message: "not found" } }),
  );
});

server.listen(PORT, () => console.log(`mock anthropic on :${PORT}`));
