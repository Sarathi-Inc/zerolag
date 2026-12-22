import { ApiError, api, errorMessage } from "./api";

/** Typed client for /api/organisation. Shapes follow the API's JSON. */

export type OrgRole = "admin" | "member";

export interface OrgMember {
  user_id: string;
  email: string;
  role: OrgRole;
  /** department ids; always includes Everyone's */
  departments: string[];
  /** Admins only: the person's daily share (dollars, 2 decimals), whether it's the default,
   *  and today's spend total. Never a breakdown by agent, thread or tool. */
  share_usd?: string;
  share_is_default?: boolean;
  /** the most this person's share can be: the organisation's ceiling, or lower when Zerolag
   *  capped this person */
  share_ceiling_usd?: string;
  spent_today?: string;
}

/** Admins only. A null total means no organisation limit: only each person's share applies. */
export interface OrgBudget {
  /** the most a share can be: the organisation's daily total, else the platform default */
  share_ceiling_usd: string;
  daily_cap_usd: string | null;
  monthly_cap_usd: string | null;
  spent_today: string;
  spent_this_month: string;
}

export interface OrgDepartment {
  id: string;
  name: string;
  is_default: boolean;
  member_ids: string[];
}

export interface OrgInvite {
  id: string;
  email: string;
  role: OrgRole;
  created_at: string;
  expires_at: string;
}

export interface Organisation {
  id: string;
  name: string;
  /** the caller's own role */
  role: OrgRole;
  members: OrgMember[];
  departments: OrgDepartment[];
  /** empty for members */
  invites: OrgInvite[];
  /** admins only */
  budget?: OrgBudget;
}

export const ROLE_LABELS: Record<OrgRole, string> = { admin: "Admin", member: "Member" };
export const EVERYONE_NOTE = "Everyone in your organisation";
export const LEAVE_CONFIRM = "You'll move to an organisation of your own. Your things come with you.";
export const INVITE_PRIVACY = "Your agents, AI employees and memory come with you and stay private.";

export const NO_ORG_LIMIT = "No organisation limit. Each person's share applies.";
export const TOTALS_NOTE = "Zerolag sets your organisation's totals.";
export const SHARE_INVALID = "Enter an amount like 5.00, or choose Default.";

/** The hint next to a share field. */
export const shareHint = (ceiling: string) => `Up to $${ceiling}`;

/** "$1.25 of $50.00", or "$1.25" when there is no total (the caller adds NO_ORG_LIMIT). */
export const spendLine = (spent: string, cap: string | null) => (cap === null ? `$${spent}` : `$${spent} of $${cap}`);

/** What the admin typed as a share: the amount with 2 decimals, null when empty, or undefined
 *  when it isn't an amount from 0 to 10000 with at most 2 decimals. */
export function parseShare(input: string): string | null | undefined {
  const t = input.trim().replace(/^\$/, "");
  if (t === "") return null;
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return undefined;
  const n = Number(t);
  return n <= 10000 ? n.toFixed(2) : undefined;
}

export type ShareCommit = { kind: "none" } | { kind: "invalid" } | { kind: "set"; cap: string };

/** What leaving the share field does. It never clears the share: only the explicit Default
 *  button does. Emptied or bad text is invalid; an empty field for a default share, or the
 *  amount already set, does nothing. */
export function shareCommit(input: string, m: Pick<OrgMember, "share_usd" | "share_is_default">): ShareCommit {
  const cap = parseShare(input);
  if (cap === undefined) return { kind: "invalid" };
  if (cap === null) return m.share_is_default ? { kind: "none" } : { kind: "invalid" };
  if (!m.share_is_default && cap === m.share_usd) return { kind: "none" };
  return { kind: "set", cap };
}

/** The line on Home for one waiting invite. */
export const inviteLine = (invitedBy: string | null, organisation: string) => `${invitedBy ?? "Someone"} invited you to join ${organisation}.`;

const B = "/api/organisation";
const member = (id: string) => `${B}/members/${encodeURIComponent(id)}`;
const dept = (id: string) => `${B}/departments/${encodeURIComponent(id)}`;
const invite = (id: string) => `${B}/invites/${encodeURIComponent(id)}`;

export const getOrganisation = () => api<Organisation>(B);
export const renameOrganisation = (name: string) => api<unknown>(B, { method: "PATCH", body: { name } });

export const inviteMember = (email: string, role: OrgRole) =>
  api<unknown>(`${B}/invites`, { method: "POST", body: { email, role } });
export const withdrawInvite = (id: string) => api<void>(invite(id), { method: "DELETE" });
export const acceptInvite = (id: string) => api<unknown>(`${invite(id)}/accept`, { method: "POST", body: {} });
export const declineInvite = (id: string) => api<unknown>(`${invite(id)}/decline`, { method: "POST", body: {} });
export const leaveOrganisation = () => api<unknown>(`${B}/leave`, { method: "POST", body: {} });

export const setMemberRole = (userId: string, role: OrgRole) =>
  api<unknown>(member(userId), { method: "PATCH", body: { role } });
export const removeMember = (userId: string) => api<void>(member(userId), { method: "DELETE" });
/** Set a member's daily share, or null to return it to the default. Admins only. */
export const setMemberShare = (userId: string, dailyCapUsd: string | null) =>
  api<OrgMember>(`${member(userId)}/share`, { method: "PUT", body: { daily_cap_usd: dailyCapUsd } });

export const createDepartment = (name: string) => api<unknown>(`${B}/departments`, { method: "POST", body: { name } });
export const renameDepartment = (id: string, name: string) => api<unknown>(dept(id), { method: "PATCH", body: { name } });
export const deleteDepartment = (id: string) => api<void>(dept(id), { method: "DELETE" });
export const setDepartmentMembers = (id: string, userIds: string[]) =>
  api<unknown>(`${dept(id)}/members`, { method: "PUT", body: { user_ids: userIds } });

/** Refresh `me` after a change that already went through. Returns false when the refresh failed,
 *  so the caller can reload the page instead of calling the change a failure. */
async function refreshed(refresh: () => Promise<void>): Promise<boolean> {
  try {
    await refresh();
    return true;
  } catch {
    return false;
  }
}

/** Join an invite, then refresh `me` so the page and sidebar see the new organisation. */
export async function joinInvite(id: string, refresh: () => Promise<void>): Promise<boolean> {
  await acceptInvite(id);
  return refreshed(refresh);
}

/** Decline an invite, then refresh `me` so the notice goes. */
export async function turnDownInvite(id: string, refresh: () => Promise<void>): Promise<boolean> {
  await declineInvite(id);
  return refreshed(refresh);
}

/** Leave, then refresh `me` (the person lands in an organisation of their own). */
export async function leaveAndRefresh(refresh: () => Promise<void>): Promise<boolean> {
  await leaveOrganisation();
  return refreshed(refresh);
}

/** Remove a member, then reload the organisation. Runs only once the person has confirmed. */
export async function removeAndReload(userId: string, reload: () => Promise<void>): Promise<void> {
  await removeMember(userId);
  await reload();
}

/** Handing over: what a member or former member owns that is shared with the organisation. */
export interface HandoverAgent {
  id: string;
  title: string;
  kind: "agent" | "employee";
  /** a lead AI employee's team members, who move with it */
  team_members: string[];
}
export interface HandoverCandidates {
  agents: HandoverAgent[];
  skills: { id: string; name: string }[];
}
export interface FormerMember {
  user_id: string;
  email: string;
  things: number;
}
export interface HandoverResult {
  message: string;
  project_ids: string[];
  skill_ids: string[];
}

export const HAND_OVER = "Hand over";
export const FORMER_MEMBERS = "Things left by former members";
export const handedOver = (email: string) => `Handed over to ${email}.`;

/** One row in the handover dialog. */
export interface HandoverItem {
  key: string;
  type: "agent" | "skill";
  id: string;
  label: string;
  /** "AI employee", "Agent" or "Skill" */
  kind: string;
  /** "Brings its team: …" for a lead with members */
  detail?: string;
}

/** The dialog's list: agents and AI employees (a lead with the team it brings), then skills. */
export function handoverItems(c: HandoverCandidates): HandoverItem[] {
  return [
    ...c.agents.map((a) => ({
      key: `agent:${a.id}`,
      type: "agent" as const,
      id: a.id,
      label: a.title,
      kind: a.kind === "employee" ? "AI employee" : "Agent",
      detail: a.team_members.length ? `Brings its team: ${a.team_members.join(", ")}` : undefined,
    })),
    ...c.skills.map((s) => ({ key: `skill:${s.id}`, type: "skill" as const, id: s.id, label: s.name, kind: "Skill" })),
  ];
}

/** Who can receive: current members other than the giver. The API also refuses disabled people. */
export const receiverOptions = (org: Organisation, giverId: string) => org.members.filter((m) => m.user_id !== giverId);

/** The POST body for the chosen rows. */
export function handoverBody(items: HandoverItem[], chosen: Set<string>, toUserId: string) {
  const picked = items.filter((i) => chosen.has(i.key));
  return {
    to_user_id: toUserId,
    project_ids: picked.filter((i) => i.type === "agent").map((i) => i.id),
    skill_ids: picked.filter((i) => i.type === "skill").map((i) => i.id),
  };
}

export const getFormerMembers = () => api<FormerMember[]>(`${B}/former-members`);
/** What the person has that can be handed over; null when nothing of theirs is shared (404). */
export async function getHandover(userId: string): Promise<HandoverCandidates | null> {
  try {
    const c = await api<HandoverCandidates>(`${member(userId)}/handover`);
    return c.agents.length || c.skills.length ? c : null;
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}
export type RemoveStep = { kind: "handover"; candidates: HandoverCandidates } | { kind: "remove" } | { kind: "error"; message: string };

/** What Remove does next: offer Hand over when the person has things shared with the
 *  organisation, go straight to Remove when they have none, and stop with the error when the
 *  lookup failed (so nothing is removed without the offer). */
export async function removeStep(load: () => Promise<HandoverCandidates | null>): Promise<RemoveStep> {
  try {
    const candidates = await load();
    return candidates ? { kind: "handover", candidates } : { kind: "remove" };
  } catch (e) {
    return { kind: "error", message: errorMessage(e) };
  }
}
export const handOver = (userId: string, body: ReturnType<typeof handoverBody>) =>
  api<HandoverResult>(`${member(userId)}/handover`, { method: "POST", body });
