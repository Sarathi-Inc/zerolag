import type { Integration, Template } from "../data/types";

/** The Level 1 starter prompts: each is a chat or a one-shot input → output agent. */
export const LEVEL1_TEMPLATES: Template[] = [
  {
    id: "tpl-faq",
    name: "Customer FAQ assistant",
    description: "Answers common customer questions",
    icon: "headset",
    group: "Chat agents",
    prompt:
      "Build a customer FAQ assistant that answers common questions about our product, shipping and returns, and points people to our support email when it doesn't know.",
  },
  {
    id: "tpl-writing",
    name: "Writing assistant",
    description: "Drafts and polishes emails and short docs",
    icon: "pen",
    group: "Chat agents",
    prompt: "Build a writing assistant that helps me draft, rewrite and polish emails and short documents in a clear, professional voice.",
  },
  {
    id: "tpl-tickets",
    name: "Ticket classifier",
    description: "Sorts a ticket by category and urgency",
    icon: "tag",
    group: "Input → output",
    prompt:
      "Build a ticket classifier: I paste a customer ticket and it returns the category, the urgency (low, medium or high) and a one-line summary as JSON.",
  },
  {
    id: "tpl-meetings",
    name: "Meeting-notes summarizer",
    description: "Turns raw notes into decisions and actions",
    icon: "notes",
    group: "Input → output",
    prompt:
      "Build a meeting-notes summarizer: I paste raw meeting notes and it returns a short summary, the key decisions and the action items with owners.",
  },
];

const i = (id: string, name: string, description: string, category: string, grants: string, connected = false): Integration => ({ id, name, description, category, grants, connected });

export const SAMPLE_INTEGRATIONS: Integration[] = [
  i("int-gmail", "Gmail", "Read and send email.", "Communication", "This lets your agents read and draft emails.", true),
  i("int-slack", "Slack", "Post and read channel messages.", "Communication", "This lets your agents post and read messages in channels you choose."),
  i("int-shopify", "Shopify", "Orders, customers and products.", "Commerce", "This lets your agents look up orders, customers and products.", true),
  i("int-notion", "Notion", "Pages and databases.", "Knowledge", "This lets your agents read and update the pages you share."),
  i("int-postgres", "Postgres", "Read-only SQL queries.", "Data", "This lets your agents run read-only queries."),
  i("int-hubspot", "HubSpot", "Contacts, deals and companies.", "CRM", "This lets your agents read and update contacts, deals and companies."),
  i("int-webhook", "Webhook", "Send events to any URL.", "Developer", "This lets your agents send events to a URL you set.", true),
  i("int-mcp", "MCP server", "Connect any MCP server.", "Developer", "This lets your agents use the tools that server exposes."),
  i("int-drive", "Google Drive", "Read files and folders.", "Knowledge", "This lets your agents read files and folders you share."),
  i("int-stripe", "Stripe", "Payments, invoices and customers.", "Commerce", "This lets your agents look up payments, invoices and customers."),
];
