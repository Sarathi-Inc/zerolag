import { api, ApiError, redirectToSignIn } from "./api";
import { getDraft } from "./data/creation";

/** Typed client for /api/skills and an agent's skills. Shapes follow the API's JSON. */

export type SkillSource = "zerolag" | "imported" | "yours";

/** What a skill is called in the Studio, by where it came from. */
export const SOURCE_LABELS: Record<SkillSource, string> = {
  zerolag: "From Zerolag",
  imported: "Imported",
  yours: "Yours",
};

export interface SkillSummary {
  name: string;
  description: string;
  source: SkillSource;
  version: number;
  delegate_enabled: boolean;
  /** how many of the owner's agents have it in their plan (0 for Zerolag's own) */
  used_by: number;
  /** a newer version written through a personal token that Delegate hasn't taken yet */
  pending_token_version: number | null;
}

export interface SkillVersionInfo {
  version: number;
  author: "owner" | "zerolag" | "token";
  token_name: string | null;
  created_at: string | null;
}

export interface SkillUse {
  agent_id: string;
  title: string;
  /** the version the agent's plan pins (null when it pins none) */
  version: number | null;
}

export interface SkillText {
  name: string;
  description: string;
  source: SkillSource;
  source_url: string | null;
  version: number;
  body: string;
  files: Record<string, string>;
  license: string | null;
}

export interface SkillDetail extends SkillText {
  delegate_enabled: boolean;
  delegate_version: number | null;
  pending_token_version: number | null;
  versions: SkillVersionInfo[];
  used_by: SkillUse[];
}

export interface SkillPreview {
  name: string;
  description: string;
  body: string;
  files: Record<string, string>;
  license: string | null;
  source_url: string | null;
  /** the owner already has a skill with this name */
  exists?: boolean;
}

export interface UpdateCheck extends SkillPreview {
  changed: boolean;
  current_version: number;
}

/** A skill an agent's plan pins. */
export interface SkillPin {
  name: string;
  version: number;
}

export interface SkillContent {
  description: string;
  body: string;
  files: Record<string, string>;
  license?: string | null;
}

// --- labels and grouping -------------------------------------------------------------------------

const GROUP_ORDER: SkillSource[] = ["yours", "imported", "zerolag"];

/** The library as the list shows it: Yours, Imported, then From Zerolag; empty groups left out. */
export function groupBySource(skills: SkillSummary[]): { source: SkillSource; label: string; skills: SkillSummary[] }[] {
  return GROUP_ORDER.map((source) => ({
    source,
    label: SOURCE_LABELS[source],
    skills: skills.filter((s) => s.source === source).sort((a, b) => a.name.localeCompare(b.name)),
  })).filter((g) => g.skills.length > 0);
}

/** Zerolag's own skills can be copied and switched for Delegate, never changed. */
export const isEditable = (source: SkillSource) => source !== "zerolag";

// --- calls ---------------------------------------------------------------------------------------

const B = "/api/skills";
const at = (name: string) => `${B}/${encodeURIComponent(name)}`;

export const listSkills = () => api<SkillSummary[]>(B);
export const getSkill = (name: string) => api<SkillDetail>(at(name));
export const getSkillVersion = (name: string, version: number) => api<SkillText>(`${at(name)}/versions/${version}`);

/** Creates a skill (`create`) or saves a new version of an existing one. */
export const saveSkill = (name: string, content: SkillContent, create: boolean) =>
  create
    ? api<{ name: string; version: number }>(B, { method: "POST", body: { name, ...content } })
    : api<{ name: string; version: number }>(at(name), { method: "PUT", body: content });

/** A zip or a SKILL.md, as multipart (the API sniffs the kind). */
export async function uploadSkill(file: File): Promise<{ name: string; version: number }> {
  const form = new FormData();
  form.append("file", file, file.name);
  const res = await fetch(`${B}/upload`, { method: "POST", credentials: "same-origin", body: form });
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    /* empty or non-JSON body */
  }
  if (res.ok) return data as { name: string; version: number };
  const d = (data as { detail?: unknown } | null)?.detail;
  if (res.status === 401 && typeof window !== "undefined") redirectToSignIn();
  throw new ApiError(res.status, typeof d === "string" ? d : res.statusText || "Something went wrong", typeof d === "string");
}

export const previewImport = (url: string) => api<SkillPreview>(`${B}/import/preview`, { method: "POST", body: { url } });
export const importSkill = (url: string) =>
  api<{ name: string; version: number; license: string | null }>(`${B}/import`, { method: "POST", body: { url } });
export const checkUpdate = (name: string) => api<UpdateCheck>(`${at(name)}/check-update`, { method: "POST", body: {} });
export const copySkill = (name: string, newName: string) =>
  api<{ name: string; version: number }>(`${at(name)}/copy`, { method: "POST", body: { new_name: newName } });
export const setDelegate = (name: string, enabled: boolean) =>
  api<{ enabled: boolean }>(`${at(name)}/delegate`, { method: "PUT", body: { enabled } });
export const acceptVersion = (name: string, version: number) =>
  api<{ version: number }>(`${at(name)}/accept`, { method: "POST", body: { version } });
export const deleteSkill = (name: string) => api<{ ok: boolean }>(at(name), { method: "DELETE" });

/** Sets an agent's skills (all of them, each with its pinned version): a new plan version put live. */
export const setAgentSkills = (agentId: string, skills: SkillPin[]) =>
  api<{ version: number }>(`/api/agents/${encodeURIComponent(agentId)}/skills`, { method: "PUT", body: skills });

// --- pins ----------------------------------------------------------------------------------------

/** A pin is behind when the library holds a newer version of that skill. */
export const isBehind = (pin: { name?: string; version: number | null }, latest: number | undefined) =>
  latest !== undefined && pin.version !== null && pin.version < latest;

/** `pins` with one skill's version replaced (the others stay as they are). */
export const withVersion = (pins: SkillPin[], name: string, version: number): SkillPin[] =>
  pins.map((p) => (p.name === name ? { ...p, version } : p));

/** The agents using this skill whose pin is behind its latest version. */
export const agentsBehind = (skill: Pick<SkillDetail, "version" | "used_by">): SkillUse[] =>
  skill.used_by.filter((u) => isBehind(u, skill.version));

/** Moves every agent behind to the latest version of `skill`, keeping each one's other skills.
 *  One agent failing doesn't stop the rest; its title and the API's sentence are returned. */
export async function updateAllAgents(
  skill: Pick<SkillDetail, "name" | "version" | "used_by">,
): Promise<{ updated: number; failed: { title: string; message: string }[] }> {
  let updated = 0;
  const failed: { title: string; message: string }[] = [];
  for (const use of agentsBehind(skill)) {
    try {
      const draft = await getDraft(use.agent_id);
      const pins = (draft.prd?.skills ?? []) as SkillPin[];
      await setAgentSkills(use.agent_id, withVersion(pins, skill.name, skill.version));
      updated += 1;
    } catch (e) {
      failed.push({ title: use.title, message: e instanceof ApiError && e.detail ? e.detail : "Couldn't update it — try again." });
    }
  }
  return { updated, failed };
}

// --- words ---------------------------------------------------------------------------------------

/** Who wrote a version, in a few words. */
export function authorLabel(v: Pick<SkillVersionInfo, "author" | "token_name">): string {
  if (v.author === "token") return v.token_name ? `New version from ${v.token_name}` : "New version from an AI tool";
  return v.author === "zerolag" ? "Zerolag" : "You";
}

/** The token name behind a version waiting for Delegate, for "New version from <name>". */
export function pendingFrom(skill: Pick<SkillDetail, "pending_token_version" | "versions">): string | null {
  if (skill.pending_token_version === null) return null;
  const v = skill.versions.find((x) => x.version === skill.pending_token_version);
  return v?.token_name ?? "an AI tool";
}

export const usedByLine = (n: number) => (n === 0 ? "Not used by any agent" : `Used by ${n} ${n === 1 ? "agent" : "agents"}`);

/** The sentence after Update all agents. */
export function updateAllSummary(r: { updated: number; failed: { title: string; message: string }[] }): string {
  const done = r.updated ? `Updated ${r.updated} ${r.updated === 1 ? "agent" : "agents"}.` : "";
  const bad = r.failed.length ? `Couldn't update ${r.failed.map((f) => f.title).join(", ")}: ${r.failed[0].message}` : "";
  return [done, bad].filter(Boolean).join(" ");
}
