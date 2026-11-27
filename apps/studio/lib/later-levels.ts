// Features beyond Level 1, and the level each arrives in. One list for the
// later-level panels, the agent Overview cards and the composer chips, so they
// all agree; e2e/later-level.spec.ts checks it against GET /api/capabilities.

export type LaterArea = "knowledge" | "tools" | "browser" | "skills" | "memory" | "schedule" | "integrations";

export interface LaterFeature {
  /** panel heading: "<feature> are coming in <level>" */
  feature: string;
  level: string;
  /** the `not_yet` entry of /api/capabilities this belongs to */
  capability: string;
}

const INTEGRATIONS_SCHEDULES = "App integrations (Gmail, Slack…), schedules and approvals";

export const LATER_LEVELS: Record<LaterArea, LaterFeature> = {
  knowledge: { feature: "Documents and knowledge", level: "Level 4", capability: "Documents and knowledge" },
  tools: { feature: "Tools and web search", level: "Level 2", capability: "Tools and web search" },
  browser: { feature: "Browser tasks", level: "Level 2", capability: "Tools and web search" },
  skills: { feature: "Skills", level: "Level 9", capability: "Finding new skills on its own" },
  memory: { feature: "Saved memories", level: "Level 6", capability: "Memory across conversations" },
  schedule: { feature: "Schedules", level: "Level 5", capability: INTEGRATIONS_SCHEDULES },
  integrations: { feature: "App integrations", level: "Level 5", capability: INTEGRATIONS_SCHEDULES },
};
