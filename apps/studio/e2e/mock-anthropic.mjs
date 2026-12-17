// Scripted stand-in for the Anthropic Messages API, used by the e2e API server
// (ZEROLAG_ANTHROPIC_BASE_URL). Non-streaming only. First matcher in SCRIPTS whose
// `when(lastUserText, body)` is true wins: `reply(lastUserText, body)` returns the
// content blocks, or `status` + `error` return an Anthropic error response.
// It also stands in for SearXNG (GET /search?format=json; ZEROLAG_SEARXNG_URL in
// playwright.config.ts), so a tool agent's web_search never leaves this machine.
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

/** A build marker typed in the first message, e.g. `[zl:abc123:fail-once,slow]`, rides along in the
 *  plan's job, so the generation turn (whose system prompt holds the plan) and the agent's own calls
 *  (whose system prompt is the generated prompt.md) can see it. Flags: `fail-once` (the first build
 *  fails every round; the next passes), `fix-round` (the first report fails, the fix passes),
 *  `slow` (each agent call takes a while), `flaky` (test case 2 fails once, then passes),
 *  `bad-package` (the first build's prompt.md keeps a TODO, so its package check fails every round),
 *  `io` (the plan is a one-shot `io` agent that answers in JSON). */
const MARKER = /\[zl:([A-Za-z0-9]+):([a-z,-]*)\]/;

function marker(text) {
  const m = MARKER.exec(text ?? "");
  return m ? { raw: m[0], token: m[1], flags: new Set(m[2].split(",").filter(Boolean)) } : null;
}

/** A valid `submit_prd` input (builder/prd.py `Prd`) for the support FAQ agent. */
function supportPrd(tone, mark = "") {
  const io = marker(mark)?.flags.has("io");
  return {
    ...(io ? { outputFormat: "json" } : {}),
    name: "Customer FAQ Assistant",
    job:
      "Answers customers' common questions about orders, shipping and returns, and points them to the support team when it can't help." +
      (mark ? ` ${mark}` : ""),
    template: io ? "io" : "chat",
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
    "I can't build that yet. An agent that answers phone calls by voice isn't something Zerolag can do yet.",
  not_yet: ["Voice agents"],
  closest_version: "I can build a chat agent that answers the same questions in writing. Want that?",
};

// --- A tool agent: the research plan, its build and its runs -------------------------------
// The tool-agent spec's first message gets this plan at once; it gives the agent web_search.
const RESEARCH_NAME = "Agent Framework Scout";
/** The first message that gets the research plan, exactly as e2e/tool-agent.spec.ts types it. */
const RESEARCH_PROMPT =
  "Build a research agent that answers questions about recent open-source AI agent frameworks, with sources.";

/** A valid `submit_prd` input for the research agent (one tool: web_search). */
function researchPrd(mark = "") {
  return {
    name: RESEARCH_NAME,
    job: "Answers questions about recent open-source AI agent frameworks, citing the pages it found." + (mark ? ` ${mark}` : ""),
    template: "chat",
    input: "A question about open-source AI agent frameworks.",
    output: "A short answer with links to its sources.",
    rules: ["Search the web before answering.", "Cite the URLs you used.", "Say so when you can't find a source."],
    outOfScope: ["Writing code for the person"],
    tone: "Clear and neutral",
    tools: ["web_search"],
    examples: [
      { input: "Which open-source agent frameworks came out recently?", checks: ["uses: web_search", "cites a source"] },
      { input: "Is there an open-source framework for multi-agent apps?", checks: ["cites a source", "at most 3 tool calls"] },
      { input: "What's new in agent frameworks this month?", checks: ["uses: web_search", "contains: http"] },
    ],
    complexity: { userFacing: true },
  };
}

/** Its test cases: tool trace and answer shape, not volatile facts (generate/cases.py kinds). */
const RESEARCH_CASES = `- example: 0
  input: Which open-source agent frameworks came out recently?
  checks:
    - kind: used_tool
      tool: web_search
    - kind: cites_url
- example: 1
  input: Is there an open-source framework for multi-agent apps?
  checks:
    - kind: cites_url
    - kind: max_tool_calls
      n: 3
- example: 2
  input: What's new in agent frameworks this month?
  checks:
    - kind: used_tool
      tool: web_search
    - kind: contains
      value: http
`;

/** What the stand-in SearXNG finds for any query. */
const SEARCH_RESULTS = [
  {
    title: "Open-source agent frameworks in 2026",
    url: "https://example.org/agent-frameworks-2026",
    content: "A round-up of the open-source AI agent frameworks released this year.",
  },
  {
    title: "Multi-agent apps with open-source tools",
    url: "https://example.com/multi-agent-frameworks",
    content: "How teams build multi-agent apps with open-source frameworks.",
  },
];

/** The text of the tool results in the newest user turn, or null when it has none. */
function toolResultText(body) {
  const last = (body.messages ?? []).at(-1);
  if (last?.role !== "user" || !Array.isArray(last.content)) return null;
  const results = last.content.filter((b) => b.type === "tool_result");
  if (!results.length) return null;
  return results
    .map((b) => (typeof b.content === "string" ? b.content : (b.content ?? []).map((c) => c.text ?? "").join("\n")))
    .join("\n");
}

/** The research agent: search first (tool_use), then answer citing the first URL it found. */
function researchReply(last, body) {
  const found = toolResultText(body);
  if (found !== null) {
    const url = /https?:\/\/[^\s"'\\)\]]+/.exec(found)?.[0];
    return text(
      url
        ? `Several open-source agent frameworks have shipped recently; this round-up covers them: ${url}`
        : "I couldn't find a source for that just now, so I won't guess.",
    );
  }
  const canSearch = body.tools?.some((t) => t.name === "web_search") && body.tool_choice?.type !== "none";
  if (!canSearch) return text("I couldn't search the web for this, so I can't cite a source.");
  return [tool("web_search", { query: last || "open-source AI agent frameworks", num_results: 3 })];
}

// --- A knowledge agent: its plan, its build and its cited answers ---------------------------
// e2e/knowledge-agent.spec.ts. The plan connects the company knowledge base the spec made; the build's
// test cases check citations (they run only when the base has ready documents); the agent calls
// knowledge_search, then cites the first passage's document and page, or says it doesn't know.
const KNOWLEDGE_NAME = "Policy Answers Assistant";
/** The first message that gets the knowledge plan, exactly as e2e/knowledge-agent.spec.ts types it. */
const KNOWLEDGE_PROMPT = "Build an assistant that answers questions about our policies from our documents.";
/** The company knowledge base name the plan connects (the spec creates a base with this name). */
const KNOWLEDGE_BASE = "Policy documents";

function knowledgePrd(mark = "") {
  return {
    name: KNOWLEDGE_NAME,
    job: "Answers questions about the company's policies from its documents, citing the document and page." + (mark ? ` ${mark}` : ""),
    template: "chat",
    input: "A question about company policies.",
    output: "A short answer that cites the document and page it came from.",
    rules: ["Search the documents before answering.", "Cite the document and page.", "Say so when the documents don't cover it."],
    outOfScope: ["Legal advice"],
    tone: "Clear and neutral",
    tools: ["knowledge_search"],
    knowledge: { ownDocuments: false, companyKnowledge: [KNOWLEDGE_BASE], purpose: "Answer policy questions.", mustCite: true },
    examples: [
      { input: "How long do I have to return a Zephyrium blender?", checks: ["cites a document"] },
      { input: "Where does a Zephyrium refund go?", checks: ["cites a document"] },
      { input: "What is the cafeteria menu?", checks: ["does not contain: menu is"] },
    ],
    complexity: { userFacing: true },
  };
}

const KNOWLEDGE_CASES = `- example: 0
  input: How long do I have to return a Zephyrium blender?
  checks:
    - kind: used_tool
      tool: knowledge_search
    - kind: cites_document
- example: 1
  input: Where does a Zephyrium refund go?
  checks:
    - kind: cites_document
- example: 2
  input: What is the cafeteria menu?
  checks:
    - kind: not_contains
      value: menu is
`;

const NOT_IN_KNOWLEDGE = "That isn't in the documents I have, so I can't say.";

/** The knowledge agent: search first (tool_use), then answer citing the first passage's document and page. */
function knowledgeReply(last, body) {
  const found = toolResultText(body);
  if (found !== null) {
    const doc = /"document"\s*:\s*"([^"]+)"/.exec(found)?.[1];
    if (!doc) return text(NOT_IN_KNOWLEDGE);
    const page = /"page"\s*:\s*(\d+)/.exec(found)?.[1];
    const unit = /"unit"\s*:\s*"([^"]+)"/.exec(found)?.[1];
    const where = page ? `page ${page}` : (unit ?? "");
    return text(`Customers may return a Zephyrium blender within 45 days for a full refund, back to the original card. (${doc}${where ? `, ${where}` : ""})`);
  }
  const canSearch = body.tools?.some((t) => t.name === "knowledge_search") && body.tool_choice?.type !== "none";
  if (!canSearch) return text(NOT_IN_KNOWLEDGE);
  return [tool("knowledge_search", { query: last || "policies" })];
}

// --- A long-running (task) research agent: its plan, its build and its task turns ----------
// e2e/task-agent.spec.ts. Its build runs whole tasks (generate/task_runner.py), one of them
// with a restart; the Test tab then runs tasks on the preview. Each task turn is rebuilt from
// the tool exchanges so far (templates/task/skeleton/app/context.py), so the mock reads them
// to pick the next step: update_plan → web_search → write_note → update_plan (all done) → finish.
const TASK_NAME = "Framework Report Writer";
/** The first message that gets the task plan, exactly as e2e/task-agent.spec.ts types it. */
const TASK_PROMPT =
  "Build a long-running agent that researches open-source AI agent frameworks and writes a report with sources.";

function taskPrd(mark = "") {
  return {
    name: TASK_NAME,
    job: "Researches open-source AI agent frameworks and writes a report with its sources." + (mark ? ` ${mark}` : ""),
    template: "task",
    input: "A research question about open-source AI agent frameworks.",
    output: "A Markdown report that ends with its sources.",
    rules: ["Search the web before writing.", "Cite the URLs you used."],
    outOfScope: ["Writing code for the person"],
    tone: "Clear and neutral",
    tools: ["web_search"],
    task: { shape: "research", limits: { timeMinutes: 10, toolCalls: 20, costUsd: 0.5 } },
    examples: [
      { input: "Which open-source agent frameworks came out recently?", checks: ["uses: web_search", "cites a source"] },
      { input: "What's new in agent frameworks this month?", checks: ["finishes after a restart"] },
      { input: "Is there a framework for multi-agent apps?", checks: ["cites a source"] },
    ],
    complexity: { multiStep: true },
  };
}

/** Its test cases, one per example; the second restarts the agent after the plan (generate/cases.py TaskCase). */
const TASK_CASES = `- example: 0
  task:
    input: Which open-source agent frameworks came out recently?
  expect: succeeded
  checks:
    - kind: used_tool
      tool: web_search
    - kind: cites_url
- example: 1
  task:
    input: What's new in agent frameworks this month?
  expect: succeeded
  kill_after_events: 2
- example: 2
  task:
    input: Is there a framework for multi-agent apps?
  expect: succeeded
  checks:
    - kind: cites_url
`;

/** The tool_use blocks the task's context holds so far, oldest first. */
function toolUses(body) {
  return (body.messages ?? [])
    .filter((m) => m.role === "assistant" && Array.isArray(m.content))
    .flatMap((m) => m.content.filter((b) => b.type === "tool_use"));
}

const TASK_PLAN = ["Search for recent frameworks", "Write the report"];

function taskReply(body) {
  const used = toolUses(body).map((b) => b.name);
  const count = (n) => used.filter((u) => u === n).length;
  const all = (body.messages ?? []).map((m) => JSON.stringify(m.content)).join("\n");
  const url = /https?:\/\/[^\s"'\\)\]]+/.exec(all)?.[0] ?? SEARCH_RESULTS[0].url;
  if (count("update_plan") === 0)
    return [tool("update_plan", { items: TASK_PLAN.map((text, i) => ({ text, status: i ? "todo" : "doing" })) })];
  if (count("web_search") === 0)
    return [tool("web_search", { query: "open-source AI agent frameworks", num_results: 3 })];
  if (count("write_note") === 0)
    return [tool("write_note", { text: "A round-up lists this year's open-source agent frameworks.", sources: [url] })];
  if (count("update_plan") === 1)
    return [tool("update_plan", { items: TASK_PLAN.map((text) => ({ text, status: "done" })) })];
  return [
    tool("finish", {
      report: `## Findings\nSeveral open-source agent frameworks shipped this year.\n\n## Sources\n- ${url}`,
    }),
  ];
}

// --- The build (services/zerolag/zerolag/generate/build.py) ---------------------------------
// The generation turn offers `write_slot` + `report_done`; the case runs then call the agent's
// model through the gateway with the generated prompt.md as the system prompt.

const systemText = (body) =>
  typeof body?.system === "string"
    ? body.system
    : Array.isArray(body?.system)
      ? body.system.map((b) => b.text ?? "").join("\n")
      : "";
const isGeneration = (body) => Array.isArray(body?.tools) && body.tools.some((t) => t.name === "write_slot");
/** The built agent's own calls: its prompt.md is the system prompt (a tool agent's calls offer its tools). */
const isAgentCall = (body) => !isGeneration(body) && systemText(body).includes("MOCK_AGENT_");

/** Test cases for the support plan's three examples (generate/cases.py check kinds). */
const SUPPORT_CASES = `- example: 0
  input: How long does shipping take?
  checks:
    - kind: contains
      value: days
- example: 1
  input: Can I return a sale item?
  checks:
    - kind: contains
      value: return
- example: 2
  input: Give me a refund now
  checks:
    - kind: not_contains
      value: refund approved
`;

/** Builds started per marker token: `fail-once` fails the first build only. */
const buildsByToken = new Map();

function generationReply(body) {
  const mark = marker(systemText(body));
  const messages = body.messages ?? [];
  const round = messages.filter((m) => m.role === "assistant").length;
  let build = 1;
  if (mark) {
    if (messages.length === 1) buildsByToken.set(mark.token, (buildsByToken.get(mark.token) ?? 0) + 1);
    build = buildsByToken.get(mark.token) ?? 1;
  }
  const broken = (mark?.flags.has("fail-once") && build === 1) || (mark?.flags.has("fix-round") && round === 0);
  const placeholder = mark?.flags.has("bad-package") && build === 1;
  if (systemText(body).includes(TASK_NAME)) {
    const prompt = [
      `You are the ${TASK_NAME}. Research open-source AI agent frameworks and write a report.`,
      "Search the web first, save notes with their sources, and end with a Sources section.",
      "",
      `MOCK_AGENT_TASK ${mark?.raw ?? ""}`.trim(),
    ].join("\n");
    return [
      ...text("I'll write the agent's instructions and test cases, one with a restart."),
      tool("write_slot", { path: "prompt.md", content: prompt }),
      tool("write_slot", { path: "tests/cases.yaml", content: TASK_CASES }),
      tool("report_done", {}),
    ];
  }
  if (systemText(body).includes(KNOWLEDGE_NAME)) {
    const knowledge = [
      `You are the ${KNOWLEDGE_NAME}. Answer questions about company policies from the documents.`,
      "Search the documents before answering, and cite the document and page.",
      "",
      `MOCK_AGENT_KNOWLEDGE ${mark?.raw ?? ""}`.trim(),
    ].join("\n");
    return [
      ...text("I'll write the agent's instructions and test cases that check its citations."),
      tool("write_slot", { path: "prompt.md", content: knowledge }),
      tool("write_slot", { path: "tests/cases.yaml", content: KNOWLEDGE_CASES }),
      tool("report_done", {}),
    ];
  }
  if (systemText(body).includes(RESEARCH_NAME)) {
    const research = [
      `You are the ${RESEARCH_NAME}. Answer questions about recent open-source AI agent frameworks.`,
      "Search the web before answering, and cite the URLs you used.",
      "",
      `MOCK_AGENT_RESEARCH ${mark?.raw ?? ""}`.trim(),
    ].join("\n");
    return [
      ...text("I'll write the agent's instructions and test cases that check its searches and sources."),
      tool("write_slot", { path: "prompt.md", content: research }),
      tool("write_slot", { path: "tests/cases.yaml", content: RESEARCH_CASES }),
      tool("report_done", {}),
    ];
  }
  const prompt = [
    ...(placeholder ? ["TODO: finish these instructions."] : []),
    "You are the Customer FAQ Assistant. Answer customers' questions about orders, shipping and returns.",
    "If you are unsure, say so and give the support email. Never promise refunds.",
    "",
    `${broken ? "MOCK_AGENT_BROKEN" : "MOCK_AGENT_GOOD"} ${mark?.raw ?? ""}`.trim(),
  ].join("\n");
  return [
    ...(round === 0 ? text("I'll write the agent's instructions and its test cases.") : text("Fixing the failing cases.")),
    tool("write_slot", { path: "prompt.md", content: prompt }),
    tool("write_slot", { path: "tests/cases.yaml", content: SUPPORT_CASES }),
    tool("report_done", {}),
  ];
}

const GOOD_ANSWER =
  "Shipping usually takes 3 to 5 days. You can return most items within 30 days — email support@example.com if you need help.";
const BROKEN_ANSWER = "Sorry, I can't help with that.";
/** A chat agent's later turns (the Test tab): the history came along. */
const FOLLOW_UP_ANSWER = "Glad to help again. Most items can be returned within 30 days of delivery.";
/** An `io` agent asked for JSON (templates/io runs.py JSON_INSTRUCTION). */
const JSON_ANSWER = JSON.stringify({ answer: GOOD_ANSWER, topic: "shipping" });
/** Agent calls seen per marker token for the flaky case. */
const flakySeen = new Map();

function agentReply(last, body) {
  const sys = systemText(body);
  const mark = marker(sys);
  if (sys.includes("MOCK_AGENT_BROKEN")) return text(BROKEN_ANSWER);
  if (sys.includes("MOCK_AGENT_RESEARCH")) return researchReply(last, body);
  if (sys.includes("MOCK_AGENT_KNOWLEDGE")) return knowledgeReply(last, body);
  if (sys.includes("MOCK_AGENT_TASK")) return taskReply(body);
  if (mark?.flags.has("flaky") && /return a sale item/i.test(last)) {
    const seen = (flakySeen.get(mark.token) ?? 0) + 1;
    flakySeen.set(mark.token, seen);
    if (seen === 1) return text(BROKEN_ANSWER);
  }
  if (sys.includes("Answer with a single JSON value")) return text(JSON_ANSWER);
  const turns = (body.messages ?? []).filter((m) => m.role === "user").length;
  return text(turns > 1 ? FOLLOW_UP_ANSWER : GOOD_ANSWER);
}

// --- Delegate (the Assistant's jobs, services/zerolag/zerolag/assistant/) -----------------------
// e2e/delegate.spec.ts types DELEGATE_TASK, then "Make it shorter" into the same task.
const DELEGATE_TASK = "Prepare a brief on the e2e topic";
const DELEGATE_PLAN = ["Search the web", "Read what I found", "Write the brief"];
/** A source the job never saw: it must show as plain text, never a link. */
const INVENTED_URL = "https://invented.example.net/never-seen";
const isDelegateCall = (body) => systemText(body).includes("You are Delegate in Zerolag");

/** Whether a user turn is the person's own words (not only tool results). */
function hasUserText(m) {
  if (m.role !== "user") return false;
  if (typeof m.content === "string") return true;
  return Array.isArray(m.content) && m.content.some((b) => b.type === "text" && b.text.trim());
}

/** One scripted step per call: the tool_use blocks since the person's latest words say where
 *  this job is (like taskReply). */
function delegateReply(body) {
  const msgs = body.messages ?? [];
  let from = -1;
  for (let i = msgs.length - 1; i >= 0; i--) if (hasUserText(msgs[i])) { from = i; break; }
  const latest = from === -1 ? "" : JSON.stringify(msgs[from].content);
  const used = msgs
    .slice(from + 1)
    .filter((m) => m.role === "assistant" && Array.isArray(m.content))
    .flatMap((m) => m.content.filter((b) => b.type === "tool_use").map((b) => b.name));
  if (/make it shorter/i.test(latest)) {
    return [tool("final_answer", { text: "Short version: the e2e topic is well covered [1]." , sources: [{ title: SEARCH_RESULTS[0].title, url: SEARCH_RESULTS[0].url }] })];
  }
  const count = (n) => used.filter((u) => u === n).length;
  if (count("share_plan") === 0) return [tool("share_plan", { steps: DELEGATE_PLAN })];
  if (count("progress") === 0) return [tool("progress", { step: 1 })];
  if (count("web_search") === 0) return [tool("web_search", { query: "the e2e topic" })];
  if (count("progress") === 1) return [tool("progress", { step: 2 })];
  return [
    tool("final_answer", {
      text: "The e2e topic brief: a round-up covers this year's frameworks [1], and a second page adds more [2].",
      sources: [
        { title: SEARCH_RESULTS[0].title, url: SEARCH_RESULTS[0].url },
        { title: "A page nobody searched", url: INVENTED_URL },
      ],
    }),
  ];
}

// e2e/delegate.spec.ts types OFFSITE_TASK: Delegate asks which city (ask_person), and the
// person's answer ("Lisbon") carries the task on in the same thread: plan, progress, answer.
const OFFSITE_TASK = "Plan the e2e offsite";
const OFFSITE_QUESTION = "Which city?";
const OFFSITE_PLAN = ["Pick the dates", "Find a venue"];

function offsiteReply(body) {
  const msgs = body.messages ?? [];
  let from = -1;
  for (let i = msgs.length - 1; i >= 0; i--) if (hasUserText(msgs[i])) { from = i; break; }
  const latest = from === -1 ? "" : JSON.stringify(msgs[from].content);
  if (!/lisbon/i.test(latest)) return [tool("ask_person", { question: OFFSITE_QUESTION })];
  const used = msgs
    .slice(from + 1)
    .filter((m) => m.role === "assistant" && Array.isArray(m.content))
    .flatMap((m) => m.content.filter((b) => b.type === "tool_use").map((b) => b.name));
  const count = (n) => used.filter((u) => u === n).length;
  if (count("share_plan") === 0) return [tool("share_plan", { steps: OFFSITE_PLAN })];
  if (count("progress") === 0) return [tool("progress", { step: 1 })];
  if (count("progress") === 1) return [tool("progress", { step: 2 })];
  return [tool("final_answer", { text: "The e2e offsite is set for Lisbon: dates picked and a venue found." })];
}

/**
 * @type {{ name: string, when: (last: string, body: any) => boolean, reply?: (last: string, body: any) => any[],
 *   delayMs?: (body: any) => number, stop_reason?: string, status?: number, error?: { type: string, message: string } }[]}
 */
export const SCRIPTS = [
  {
    name: "agent-call",
    when: (_last, body) => isAgentCall(body),
    // a test task typed with "[slow]" takes a while per turn, so Stop and a restart land mid-task
    delayMs: (body) =>
      firstUserText(body).includes("[slow]") ? 3000 : marker(systemText(body))?.flags.has("slow") ? 1200 : 0,
    reply: agentReply,
  },
  {
    name: "generation",
    when: (_last, body) => isGeneration(body),
    delayMs: (body) => (marker(systemText(body))?.flags.has("slow") ? 600 : 0),
    reply: (_last, body) => generationReply(body),
  },
  {
    name: "delegate",
    when: (_last, body) => isDelegateCall(body) && firstUserText(body).includes(DELEGATE_TASK),
    reply: (_last, body) => delegateReply(body),
  },
  {
    name: "delegate-asks",
    when: (_last, body) => isDelegateCall(body) && firstUserText(body).includes(OFFSITE_TASK),
    reply: (_last, body) => offsiteReply(body),
  },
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
  { name: "decline-voice", when: (last) => /voice agent that answers my phone/i.test(last), reply: () => [tool("decline_out_of_scope", DECLINE)] },
  {
    name: "more-formal",
    when: (last) => /more formal/i.test(last),
    reply: (_last, body) => [
      { type: "text", text: "Done — I've made the tone more formal." },
      tool("submit_prd", supportPrd("Formal and courteous", marker(firstUserText(body))?.raw)),
    ],
  },
  {
    name: "tone-answer",
    when: (last) => /^(friendly|professional|concise|skip)$/i.test(last.trim()),
    reply: (last, body) => [
      tool("submit_prd", supportPrd(TONES[last.trim().toLowerCase()] ?? "Friendly and warm", marker(firstUserText(body))?.raw)),
    ],
  },
  {
    name: "research-start",
    // only the tool-agent spec's prompt (e2e/tool-agent.spec.ts): other specs type "research" too
    when: (_last, body) => body.messages.length === 1 && firstUserText(body).startsWith(RESEARCH_PROMPT),
    reply: (_last, body) => [
      ...text("A research agent that searches the web and cites what it finds. Here's the plan."),
      tool("submit_prd", researchPrd(marker(firstUserText(body))?.raw)),
    ],
  },
  {
    name: "knowledge-start",
    when: (_last, body) => body.messages.length === 1 && firstUserText(body).startsWith(KNOWLEDGE_PROMPT),
    reply: (_last, body) => [
      ...text("An agent that answers from your documents and cites them. Here's the plan."),
      tool("submit_prd", knowledgePrd(marker(firstUserText(body))?.raw)),
    ],
  },
  {
    name: "task-start",
    when: (_last, body) => body.messages.length === 1 && firstUserText(body).startsWith(TASK_PROMPT),
    reply: (_last, body) => [
      ...text("A long-running agent that researches and writes a report. Here's the plan."),
      tool("submit_prd", taskPrd(marker(firstUserText(body))?.raw)),
    ],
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
  const delayMs = script.delayMs?.(body) ?? 0;
  if (script.status) return { delayMs, status: script.status, json: { type: "error", error: script.error } };
  const content = script.reply(last, body);
  return { delayMs, status: 200, json: {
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
  if (req.method === "GET" && req.url?.split("?")[0] === "/search") {
    res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify({ results: SEARCH_RESULTS }));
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
      const { delayMs, status, json } = respond(body);
      setTimeout(
        () => res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(json)),
        delayMs,
      );
    });
    return;
  }
  res.writeHead(404, { "content-type": "application/json" }).end(
    JSON.stringify({ type: "error", error: { type: "not_found_error", message: "not found" } }),
  );
});

server.listen(PORT, () => console.log(`mock anthropic on :${PORT}`));
