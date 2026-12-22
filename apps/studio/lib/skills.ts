import { api, ApiError, redirectToSignIn } from "./api";
import { getDraft } from "./data/creation";
import { audienceBody, type AudienceValue, type ShareAudience } from "./data/sharing";

/** Typed client for /api/skills and an agent's skills. Shapes follow the API's JSON. */

export type SkillSource = "zerolag" | "imported" | "yours";

/** What a skill is called in the Studio, by where it came from. */
export const SOURCE_LABELS: Record<SkillSource, string> = {
  zerolag: "From Zerolag",
  imported: "Imported",
  yours: "Yours",
};

/** What the person may do with a skill: their own ("owner"), Zerolag's, or a colleague's shared
 *  with them to use or to edit. */
export type SkillLevel = "owner" | "zerolag" | "use" | "edit";

/** Whose skill it is (the API's `_sharing`): a colleague's carries their id and email. */
export interface SkillSharing {
  level: SkillLevel;
  /** the colleague who owns it, for a skill shared with the person (else null) */
  owner_id: string | null;
  /** that colleague's email (else null) */
  shared_by: string | null;
}

export interface SkillSummary extends SkillSharing {
  name: string;
  description: string;
  source: SkillSource;
  version: number;
  delegate_enabled: boolean;
  /** how many of the owner's agents have it in their plan (0 for Zerolag's own) */
  used_by: number;
  /** a newer version (a personal token's or a co-editor's) that Delegate hasn't taken yet */
  pending_token_version: number | null;
}

export interface SkillVersionInfo {
  version: number;
  author: "owner" | "zerolag" | "token";
  /** the co-editor who wrote it (their email), else null */
  editor?: string | null;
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

export interface SkillDetail extends SkillText, SkillSharing {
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

/** A skill an agent's plan pins; `ownerId` names the colleague whose shared skill it is. */
export interface SkillPin {
  name: string;
  version: number;
  ownerId?: string;
}

/** The pin for a skill picked from the library. */
export const pinFor = (s: Pick<SkillSummary, "name" | "version" | "owner_id">): SkillPin =>
  s.owner_id ? { name: s.name, version: s.version, ownerId: s.owner_id } : { name: s.name, version: s.version };

export interface SkillContent {
  description: string;
  body: string;
  files: Record<string, string>;
  license?: string | null;
}

// --- labels and grouping -------------------------------------------------------------------------

const GROUP_ORDER: SkillSource[] = ["yours", "imported", "zerolag"];
export const SHARED_GROUP = "Shared with you";

const isShared = (s: Pick<SkillSharing, "level">) => s.level === "use" || s.level === "edit";

/** The library as the list shows it: Yours, Imported, Shared with you (colleagues' skills), then
 *  From Zerolag; empty groups left out. */
export function groupBySource(
  skills: SkillSummary[],
): { source: SkillSource | "shared"; label: string; skills: SkillSummary[] }[] {
  const byName = (a: SkillSummary, b: SkillSummary) => a.name.localeCompare(b.name) || (a.shared_by ?? "").localeCompare(b.shared_by ?? "");
  const groups: { source: SkillSource | "shared"; label: string; skills: SkillSummary[] }[] = GROUP_ORDER.map((source) => ({
    source,
    label: SOURCE_LABELS[source],
    skills: skills.filter((s) => s.source === source && !isShared(s)).sort(byName),
  }));
  groups.splice(2, 0, { source: "shared", label: SHARED_GROUP, skills: skills.filter(isShared).sort(byName) });
  return groups.filter((g) => g.skills.length > 0);
}

/** Who may change the skill's text: its owner, or a colleague it is shared with to edit. Zerolag's
 *  own skills can be copied and switched for Delegate, never changed. */
export const isEditable = (s: Pick<SkillSharing, "level">) => s.level === "owner" || s.level === "edit";

/** Deleting and sharing a skill stay its owner's. */
export const isOwnSkill = (s: Pick<SkillSharing, "level">) => s.level === "owner";

/** The line under a colleague's skill: who shared it (null for the person's own and Zerolag's). */
export const sharedByLine = (s: Pick<SkillSharing, "shared_by">) => (s.shared_by ? `Shared by ${s.shared_by}` : null);

/** What the person may do with a colleague's skill, in two words. */
export const levelLabel = (level: SkillLevel) => (level === "edit" ? "Can edit" : level === "use" ? "Can use" : null);

/** A skill's page: a colleague's names its owner, since names can clash with the person's own. */
export const skillHref = (s: Pick<SkillSummary, "name" | "owner_id">) =>
  `/skills/${encodeURIComponent(s.name)}${s.owner_id ? `?${new URLSearchParams({ owner: s.owner_id }).toString()}` : ""}`;

// --- calls ---------------------------------------------------------------------------------------

const B = "/api/skills";
/** A skill's path; `owner` (a colleague's id) picks their shared skill of that name. */
const at = (name: string, rest = "", owner?: string | null) =>
  `${B}/${encodeURIComponent(name)}${rest}${owner ? `?${new URLSearchParams({ owner }).toString()}` : ""}`;

export const listSkills = () => api<SkillSummary[]>(B);
export const getSkill = (name: string, owner?: string | null) => api<SkillDetail>(at(name, "", owner));
export const getSkillVersion = (name: string, version: number, owner?: string | null) =>
  api<SkillText>(at(name, `/versions/${version}`, owner));

/** Creates a skill (`create`) or saves a new version of an existing one (a colleague's, by
 *  `owner`, when it is shared with the person to edit). */
export const saveSkill = (name: string, content: SkillContent, create: boolean, owner?: string | null) =>
  create
    ? api<{ name: string; version: number }>(B, { method: "POST", body: { name, ...content } })
    : api<{ name: string; version: number }>(at(name, "", owner), { method: "PUT", body: content });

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
export const checkUpdate = (name: string, owner?: string | null) =>
  api<UpdateCheck>(at(name, "/check-update", owner), { method: "POST", body: {} });
export const copySkill = (name: string, newName: string, owner?: string | null) =>
  api<{ name: string; version: number }>(at(name, "/copy", owner), { method: "POST", body: { new_name: newName } });
export const setDelegate = (name: string, enabled: boolean, owner?: string | null) =>
  api<{ enabled: boolean }>(at(name, "/delegate", owner), { method: "PUT", body: { enabled } });
export const acceptVersion = (name: string, version: number, owner?: string | null) =>
  api<{ version: number }>(at(name, "/accept", owner), { method: "POST", body: { version } });
export const deleteSkill = (name: string) => api<{ ok: boolean }>(at(name), { method: "DELETE" });

// --- sharing a skill (Level 10, 2c): the owner's ------------------------------------------------

/** GET /api/skills/{name}/shares (the owner only): who it can reach, the one audience it is
 *  shared with now (to use or to edit), and its co-editors. */
export interface SkillShares {
  audiences: ShareAudience[];
  shares: { id: string; audience_kind: "organisation" | "department"; audience_id: string; name: string; level: "use" | "edit" }[];
  /** colleagues who may change it; `live` is false once they left the organisation */
  coeditors: { share_id: string; user_id: string; email: string; live: boolean }[];
}

export type ShareLevel = "use" | "edit";
export const SKILL_LEVEL_LABELS: Record<ShareLevel, string> = { use: "Can use", edit: "Can edit" };
export const SKILL_SHARE_LINE = "People it reaches see it in their library and can use it in their agents and Delegate.";
export const SKILL_EDIT_LINE = "Editors save new versions; your Delegate keeps its version until you accept theirs. Only you can delete or share it.";
export const SKILL_COEDITOR_LINE = "Co-editors can change this skill. Only you can delete or share it.";

/** The level it is shared at now (use when it isn't shared). */
export const currentLevel = (s: Pick<SkillShares, "shares">): ShareLevel => s.shares[0]?.level ?? "use";

export const getSkillShares = (name: string) => api<SkillShares>(at(name, "/shares"));
/** Shares it with one audience at `level`, replacing the earlier one; "only_me" stops sharing it. */
export const setSkillShares = (name: string, v: AudienceValue, level: ShareLevel) =>
  api<SkillShares>(at(name, "/shares"), { method: "PUT", body: { audience: audienceBody(v), level } });
export const addSkillCoeditor = (name: string, email: string) =>
  api<SkillShares>(at(name, "/coeditors"), { method: "POST", body: { email } });
export const removeSkillCoeditor = (name: string, shareId: string) =>
  api<void>(at(name, `/coeditors/${encodeURIComponent(shareId)}`), { method: "DELETE" });
/** A co-editor stops being one of a colleague's skill. */
export const leaveSkill = (name: string, owner: string) => api<void>(at(name, "/coeditors/me", owner), { method: "DELETE" });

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

/** Who wrote a version, in a few words; `owner` is the email of the colleague whose skill it is
 *  (a skill shared with the person), so their versions aren't "You". */
export function authorLabel(v: Pick<SkillVersionInfo, "author" | "token_name" | "editor">, owner?: string | null): string {
  if (v.editor) return v.editor;
  if (v.author === "token") return v.token_name ? `New version from ${v.token_name}` : "New version from an AI tool";
  if (v.author === "zerolag") return "Zerolag";
  return owner ?? "You";
}

/** Who wrote a version waiting for Delegate, for "New version from <name>": a co-editor's email,
 *  a token's name, the colleague who owns a shared skill, or "an AI tool". */
export function pendingFrom(skill: Pick<SkillDetail, "pending_token_version" | "versions"> & Partial<Pick<SkillDetail, "shared_by">>): string | null {
  if (skill.pending_token_version === null) return null;
  const v = skill.versions.find((x) => x.version === skill.pending_token_version);
  if (v?.editor) return v.editor;
  if (v?.author === "owner" && skill.shared_by) return skill.shared_by;
  return v?.token_name ?? "an AI tool";
}

export const usedByLine = (n: number) => (n === 0 ? "Not used by any agent" : `Used by ${n} ${n === 1 ? "agent" : "agents"}`);

/** The sentence after Update all agents. */
export function updateAllSummary(r: { updated: number; failed: { title: string; message: string }[] }): string {
  const done = r.updated ? `Updated ${r.updated} ${r.updated === 1 ? "agent" : "agents"}.` : "";
  const bad = r.failed.length ? `Couldn't update ${r.failed.map((f) => f.title).join(", ")}: ${r.failed[0].message}` : "";
  return [done, bad].filter(Boolean).join(" ");
}
