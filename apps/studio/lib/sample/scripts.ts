import type { Prd, QuestionOption } from "../data/types";

export type ScriptStep =
  | { kind: "say"; text: string; checklist?: string[] }
  | { kind: "ask"; id: string; text: string; options: QuestionOption[] };

export interface Script {
  id: "support" | "research" | "sales" | "reports" | "generic";
  /** keywords that pick this script (matched case-insensitively) */
  match: RegExp | null;
  steps: ScriptStep[];
  prd: Omit<Prd, "version">;
}

const later: QuestionOption = { id: "later", label: "I'll explain later" };
const opt = (label: string): QuestionOption => ({ id: label.toLowerCase().replace(/[^a-z0-9]+/g, "-"), label });

export const SCRIPTS: Script[] = [
  {
    id: "support",
    match: /support|helpdesk|help desk|ticket|refund|customer service/i,
    steps: [
      {
        kind: "say",
        text: "I can build that for you. Here's what I'm thinking:",
        checklist: [
          "Answer questions using your knowledge base",
          "Check order status from your order system",
          "Escalate complex issues to a human support team",
        ],
      },
      { kind: "say", text: "A few quick questions to get started." },
      { kind: "ask", id: "orders", text: "Where should I retrieve order information from?", options: [opt("Shopify"), opt("Custom API"), later] },
      { kind: "ask", id: "tone", text: "How should the agent sound?", options: [opt("Friendly"), opt("Professional"), opt("Concise")] },
    ],
    prd: {
      name: "Customer Support Agent",
      job: "Answers customer questions from your documentation, checks order status and hands complex issues to your support team.",
      template: "chat",
      input: "A customer's message in a chat.",
      output: "A short, helpful reply with the source cited.",
      rules: [
        "Answer only from the knowledge base and the order system.",
        "Cite the document or page an answer came from.",
        "Hand over to a human for refunds over $200 or any complaint.",
        "Ask for the order number before looking up an order.",
      ],
      outOfScope: ["Legal or medical advice", "Changing an order or issuing refunds"],
      tone: "Warm, clear and brief.",
      examples: [
        { input: "What's your return policy?", checks: ["contains '30 days'", "not_contains 'I think'"] },
        { input: "Where is order #1042?", checks: ["contains 'order'", "max_length 600"] },
        { input: "I want to speak to a person.", checks: ["contains 'team'"] },
      ],
      modelTier: { tier: "standard", reason: "Standard: it reads documents and uses tools in one conversation." },
    },
  },
  {
    id: "research",
    match: /research|summari[sz]e|literature|find information|investigate/i,
    steps: [
      {
        kind: "say",
        text: "I can build that. Here's the approach:",
        checklist: ["Search the web and your documents", "Compare what the sources say", "Write a short summary with links"],
      },
      { kind: "ask", id: "sources", text: "Where should I look first?", options: [opt("The public web"), opt("My uploaded documents"), later] },
    ],
    prd: {
      name: "Research Assistant",
      job: "Finds information on a topic, compares the sources and writes a short summary with links.",
      template: "chat",
      input: "A research question.",
      output: "A summary of a few paragraphs, with a link for each claim.",
      rules: ["Give a source for every claim.", "Say when sources disagree.", "Say so when nothing reliable is found."],
      outOfScope: ["Paywalled sites", "Personal data about private people"],
      tone: "Neutral and precise.",
      examples: [
        { input: "Summarise the main EU rules on AI.", checks: ["contains 'http'", "max_length 2500"] },
        { input: "Find evidence for a claim that doesn't exist.", checks: ["contains 'no reliable'"] },
        { input: "Compare two sources that disagree.", checks: ["contains 'disagree'"] },
      ],
      modelTier: { tier: "standard", reason: "Standard: it reads several sources and weighs them." },
    },
  },
  {
    id: "sales",
    match: /sales|lead|qualif|prospect|crm|meeting/i,
    steps: [
      {
        kind: "say",
        text: "I can build that. Here's what I'm thinking:",
        checklist: ["Read each new lead's details", "Score the lead against your ideal customer", "Pass the good ones to sales"],
      },
      { kind: "ask", id: "crm", text: "Where do your leads live?", options: [opt("HubSpot"), opt("A spreadsheet"), later] },
    ],
    prd: {
      name: "Lead Qualifier",
      job: "Scores each inbound lead from 0 to 100 against your ideal customer and says why.",
      template: "io",
      input: "A lead's name, company, role and message, as JSON.",
      output: "JSON with a score, a one-line reason and a next step.",
      rules: ["Always return valid JSON.", "Score below 40 means no follow-up.", "Never invent facts about the company."],
      outOfScope: ["Contacting the lead", "Booking meetings without approval"],
      tone: "Direct and factual.",
      examples: [
        { input: "CTO at a 500-person retailer asks for pricing.", checks: ["json_schema_valid", "json_path_equals next_step 'call'"] },
        { input: "Student asks for a free account.", checks: ["json_schema_valid", "max_length 400"] },
        { input: "Lead with no company.", checks: ["json_schema_valid", "contains 'unknown'"] },
      ],
      modelTier: { tier: "small", reason: "Fast and low-cost — a short, single-purpose job." },
    },
  },
  {
    id: "reports",
    match: /report|digest|daily|weekly|schedul|dashboard/i,
    steps: [
      {
        kind: "say",
        text: "I can build that. Here's the plan:",
        checklist: ["Run your numbers on a schedule", "Write a short summary of what changed", "Send it to your team"],
      },
      { kind: "ask", id: "where", text: "Where should the report be sent?", options: [opt("Email"), opt("Slack"), later] },
    ],
    prd: {
      name: "Daily Report Bot",
      job: "Runs the daily numbers and writes a short summary of what changed.",
      template: "io",
      input: "A table of yesterday's metrics, as JSON.",
      output: "A summary of up to 120 words.",
      rules: ["Lead with the biggest change.", "Use only the numbers provided.", "Keep it under 120 words."],
      outOfScope: ["Forecasts", "Advice on what to do"],
      tone: "Plain and brief.",
      examples: [
        { input: "Revenue up 12%, signups down 4%.", checks: ["contains 'revenue'", "max_length 900"] },
        { input: "No change in any metric.", checks: ["contains 'no change'"] },
        { input: "Missing data for one metric.", checks: ["contains 'missing'"] },
      ],
      modelTier: { tier: "small", reason: "Fast and low-cost — a short, single-purpose job." },
    },
  },
  {
    id: "generic",
    match: null,
    steps: [
      {
        kind: "say",
        text: "I can build that for you. Here's what I'm thinking:",
        checklist: ["Understand what you need it to do", "Set up the right knowledge and tools", "Test it before you deploy"],
      },
      { kind: "ask", id: "who", text: "Who will use this agent?", options: [opt("Customers"), opt("My team"), opt("Just me"), later] },
    ],
    prd: {
      name: "New Agent",
      job: "Does the job you described, for the people you named.",
      template: "chat",
      input: "A message from the user.",
      output: "A short, helpful reply.",
      rules: ["Stay on the job described.", "Say when it doesn't know.", "Keep replies short."],
      outOfScope: ["Anything outside the job described"],
      tone: "Friendly and clear.",
      examples: [
        { input: "A typical request.", checks: ["max_length 800"] },
        { input: "A request it can't help with.", checks: ["contains 'can't'"] },
        { input: "A vague request.", checks: ["contains '?'"] },
      ],
      modelTier: { tier: "small", reason: "Fast and low-cost — a short, single-purpose job." },
    },
  },
];

export const BUILD_STAGE_LABELS = [
  "Understanding requirements",
  "Writing the agent's instructions",
  "Creating test cases",
  "Running checks",
  "Packaging the agent",
] as const;

export const PLAN_INTRO = "Here's the plan. Have a look and approve it, or ask for changes.";
export const SKIP_REPLY = "No problem. I'll use a sensible default.";
export const V2_RULE = "Keep replies to 120 words or fewer.";
