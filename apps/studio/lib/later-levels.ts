// Features not built yet, and the level each arrives in (documents and knowledge are
// built: Level 4; schedules and the browser are AI employees': Level 5). One list for the
// later-level panels, the agent Overview cards and the composer chips, so they
// all agree; e2e/later-level.spec.ts checks it against GET /api/capabilities.

export type LaterArea = "skills" | "memory";

export interface LaterFeature {
  /** panel heading: "<feature> are coming in <level>" */
  feature: string;
  level: string;
  /** the `not_yet` entry of /api/capabilities this belongs to */
  capability: string;
}

export const LATER_LEVELS: Record<LaterArea, LaterFeature> = {
  skills: { feature: "Skills", level: "Level 9", capability: "Finding new skills on its own" },
  memory: { feature: "Saved memories", level: "Level 6", capability: "Memory across conversations" },
};
