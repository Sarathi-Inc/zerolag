// The public docs (`/docs`): the reference of `/v1` and `/mcp` that `GET /api/docs/reference`
// builds from the API's own route tables, and the words the pages show for it. Public: the
// pages render signed out and fetch nothing else (no session, no signed-in endpoint).

export const REFERENCE_PATH = "/api/docs/reference";
export const REFERENCE_ERROR = "Zerolag couldn't load the reference. Refresh the page to try again.";

/** "any", one permission, or a list (any one of them). */
export type CallPermission = string | string[];
export type Confirm = "always" | "when_confirmations_on" | "never";

export interface ReferenceCall {
  name: string;
  method: string;
  path: string;
  permission: CallPermission;
  summary: string;
  /** the body's fields and what each is, or null when the call takes no body */
  request: Record<string, string> | null;
  confirm: Confirm;
  confirm_note: string | null;
}

export interface ReferencePermission {
  name: string;
  description: string;
  implies: string[];
  requires: string[];
}

export interface ReferenceSkill {
  name: string;
  version: string;
  title: string;
  summary: string;
  url: string;
}

export interface Reference {
  api_base: string;
  mcp_url: string;
  studio: string;
  permissions: ReferencePermission[];
  calls: ReferenceCall[];
  mcp_tools: { name: string; permission: CallPermission }[];
  skills: ReferenceSkill[];
}

/** The reference, without the session cookie: it is the same for everyone. Throws a plain
 * sentence on any failure. */
export async function getReference(): Promise<Reference> {
  let res: Response;
  try {
    res = await fetch(REFERENCE_PATH, { credentials: "omit" });
  } catch {
    throw new Error(REFERENCE_ERROR);
  }
  if (!res.ok) throw new Error(REFERENCE_ERROR);
  try {
    return (await res.json()) as Reference;
  } catch {
    throw new Error(REFERENCE_ERROR);
  }
}

export function permissionWords(p: CallPermission): string {
  if (Array.isArray(p)) return p.join(" or ");
  return p === "any" ? "Any token" : p;
}

export function confirmWords(c: Confirm): string | null {
  if (c === "always") return "Waits for you";
  if (c === "when_confirmations_on") return "Waits for you when Confirm risky actions is on";
  return null;
}

export interface CallGroup {
  label: string;
  calls: ReferenceCall[];
}

/** Calls grouped by the permission they need, "Any token" first, then in the reference's
 * order of first appearance. */
export function callsByPermission(calls: ReferenceCall[]): CallGroup[] {
  const groups = new Map<string, ReferenceCall[]>();
  for (const c of calls) {
    const label = permissionWords(c.permission);
    groups.set(label, [...(groups.get(label) ?? []), c]);
  }
  const out = [...groups].map(([label, cs]) => ({ label, calls: cs }));
  return [...out.filter((g) => g.label === "Any token"), ...out.filter((g) => g.label !== "Any token")];
}

/** Copies `url` exactly. False when the browser refuses. */
export async function copyLink(
  url: string,
  clipboard: Pick<Clipboard, "writeText"> | undefined = typeof navigator === "undefined" ? undefined : navigator.clipboard,
): Promise<boolean> {
  try {
    if (!clipboard) return false;
    await clipboard.writeText(url);
    return true;
  } catch {
    return false;
  }
}

/** What each of Zerolag's skills for AI tools does, by name. A skill not listed shows only its
 * summary. */
export const SKILL_DOES: Record<string, string> = {
  "zerolag-build":
    "Starts an agent or AI employee, passes on what you want to its builder, shows you the plan and gets your yes, runs its tests, and makes changes, improvements and teams.",
  "zerolag-connect":
    "Uses the app connections you already have, asks you to connect new ones in Zerolag (keys never pass through your tool), asks for use tokens, and writes backend code that calls your agents.",
  "zerolag-operate":
    "Deploys agents and takes them offline, gives AI employees tasks, asks Delegate, watches what agents do, and keeps them improving.",
  "zerolag-company-setup":
    "Asks how your firm works, proposes a roster of AI employees and agents, and after your yes builds them one at a time, ending with one checklist for the whole firm.",
};

export const DOCS_NAV = [
  { label: "Docs", href: "/docs" },
  { label: "API", href: "/docs/api" },
  { label: "Skills", href: "/docs/skills" },
  { label: "Security", href: "/docs/security" },
];

/** The skills' closing checklist ("Before you finish"), for the person to go through. */
export const SETTINGS_CHECKLIST: { label: string; text: string }[] = [
  { label: "Token permissions", text: "Each token has only the permissions its work needs." },
  { label: "Reach", text: "Each token reaches only the agents it should. A use token reaches one." },
  { label: "Expiry", text: "You know when each token expires, and who will renew it." },
  { label: "Spending cap", text: "Each token's daily cap suits its work." },
  { label: "Confirmations", text: "Confirm risky actions is still on." },
  { label: "Apps and actions", text: "Each agent's apps and the actions it may take, from its plan, are what you expect." },
  { label: "Autonomy", text: "Each agent's mode and level. Nothing was raised without your yes." },
  { label: "Connections", text: "Every app the agents use is connected and active." },
  { label: "Deploy state", text: "You know what is live, what is paused and what is still a draft." },
];
