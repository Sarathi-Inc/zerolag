import { api } from "./api";

/** Typed client for /api/organisation. Shapes follow the API's JSON. */

export type OrgRole = "admin" | "member";

export interface OrgMember {
  user_id: string;
  email: string;
  role: OrgRole;
  /** department ids; always includes Everyone's */
  departments: string[];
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
}

export const ROLE_LABELS: Record<OrgRole, string> = { admin: "Admin", member: "Member" };
export const EVERYONE_NOTE = "Everyone in your organisation";
export const LEAVE_CONFIRM = "You'll move to an organisation of your own. Your things come with you.";
export const INVITE_PRIVACY = "Your agents, AI employees and memory come with you and stay private.";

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
