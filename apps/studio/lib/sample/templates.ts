import type { Integration, Template } from "../data/types";

export const SAMPLE_TEMPLATES: Template[] = [
  { id: "tpl-support", name: "Customer support", description: "Answer questions and resolve issues", icon: "headset", group: "Support", prompt: "Build a customer support agent that can answer questions using our documentation, check order status and escalate complex issues to our support team." },
  { id: "tpl-research", name: "Research assistant", description: "Find, analyze, and summarize information", icon: "chart", group: "Research", prompt: "Build a research assistant that finds, analyzes and summarizes information from the web and our documents." },
  { id: "tpl-sales", name: "Sales automation", description: "Qualify leads and book meetings", icon: "zap", group: "Sales", prompt: "Build a sales automation agent that qualifies leads and books meetings." },
  { id: "tpl-reports", name: "Report scheduler", description: "Run analysis and send daily reports", icon: "calendar", group: "Operations", prompt: "Build a report scheduler that runs our daily numbers and sends a summary to the team." },
];

const i = (id: string, name: string, description: string, category: string, connected = false): Integration => ({ id, name, description, category, connected });

export const SAMPLE_INTEGRATIONS: Integration[] = [
  i("int-gmail", "Gmail", "Read and send email.", "Communication", true),
  i("int-slack", "Slack", "Post and read channel messages.", "Communication"),
  i("int-shopify", "Shopify", "Orders, customers and products.", "Commerce", true),
  i("int-notion", "Notion", "Pages and databases.", "Knowledge"),
  i("int-postgres", "Postgres", "Read-only SQL queries.", "Data"),
  i("int-hubspot", "HubSpot", "Contacts, deals and companies.", "CRM"),
  i("int-webhook", "Webhook", "Send events to any URL.", "Developer", true),
  i("int-mcp", "MCP server", "Connect any MCP server.", "Developer"),
  i("int-drive", "Google Drive", "Read files and folders.", "Knowledge"),
  i("int-stripe", "Stripe", "Payments, invoices and customers.", "Commerce"),
];
