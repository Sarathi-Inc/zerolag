import type { Tool, ToolCatalogItem } from "../data/types";
import { ago } from "./time";

const t = (id: string, name: string, description: string, scopes: string[], used: number | null, over: Partial<Tool> = {}): Tool => ({
  id, name, description, scopes, status: "connected", health: "healthy",
  lastUsedAt: used === null ? null : ago(used), secretSet: true, ...over,
});

export const SAMPLE_TOOLS: Record<string, Tool[]> = {
  "customer-support-agent": [
    t("tool-1", "Search knowledge base", "Looks up answers in your indexed sources.", ["read"], 12, { secretSet: false }),
    t("tool-2", "Shopify", "Checks order status and tracking.", ["orders:read"], 35),
    t("tool-3", "Custom API", "Your internal order system.", ["read"], 90, { health: "degraded" }),
    t("tool-4", "Gmail", "Sends escalation emails to your support team.", ["send"], 240),
    t("tool-5", "Slack", "Posts escalations to #support.", ["chat:write"], 300),
    t("tool-6", "Webhook", "Notifies your helpdesk of new tickets.", ["post"], null),
  ],
  "research-assistant": [t("tool-7", "Web search", "Searches the public web.", ["read"], null, { secretSet: false })],
  "lead-qualifier": [
    t("tool-8", "HubSpot", "Reads and updates contacts.", ["contacts:read", "contacts:write"], 400),
    t("tool-9", "Slack", "Posts qualified leads to #sales.", ["chat:write"], 410),
  ],
  "daily-report-bot": [
    t("tool-10", "Postgres", "Runs read-only report queries.", ["read"], 60 * 24 * 3),
    t("tool-11", "Gmail", "Emails the daily summary.", ["send"], 60 * 24 * 3),
  ],
};

const c = (id: string, name: string, description: string, scopes: string[], secretLabel: string | null = "API key"): ToolCatalogItem => ({
  id, name, description, scopes, secretLabel,
});

export const TOOL_CATALOG: ToolCatalogItem[] = [
  c("cat-webhook", "Webhook", "Sends events to a URL you control.", ["post"], "Secret"),
  c("cat-api", "Custom API", "Calls your own HTTP API.", ["read", "write"], "API key"),
  c("cat-mcp", "MCP server", "Uses tools from an MCP server.", ["read"], "Access token"),
  c("cat-gmail", "Gmail", "Reads and sends email.", ["read", "send"], null),
  c("cat-slack", "Slack", "Posts messages to channels.", ["chat:write"], null),
  c("cat-shopify", "Shopify", "Checks orders and tracking.", ["orders:read"], null),
  c("cat-hubspot", "HubSpot", "Reads and updates contacts.", ["contacts:read", "contacts:write"], null),
  c("cat-postgres", "Postgres", "Runs read-only queries.", ["read"], "Connection string"),
  c("cat-notion", "Notion", "Reads pages and databases.", ["read"], null),
  c("cat-search", "Web search", "Searches the public web.", ["read"], null),
];
