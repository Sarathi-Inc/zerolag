// Features not built yet, and the level each arrives in (documents and knowledge are
// Levels come from docs/agent-builder-capability-levels.md. Documents and knowledge are
// built: Level 4; schedules and the browser are AI employees': Level 5; memory: Level 6; learning from feedback: Level 7; self-evolving: Level 8; teams: Level 9, all built). One list for the
// composer's + menu, so it agrees with the API; e2e/later-level.spec.ts checks it against GET /api/capabilities.

export type LaterArea = "skills";

export interface LaterFeature {
  /** panel heading: "<feature> are coming in <level>" */
  feature: string;
  level: string;
  /** the `not_yet` entry of /api/capabilities this belongs to */
  capability: string;
}

export const LATER_LEVELS: Record<LaterArea, LaterFeature> = {
  skills: { feature: "Skills", level: "a later release", capability: "Finding new skills on its own" },
};
