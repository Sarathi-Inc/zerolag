import { api } from "../api";

/** One invited email (GET /api/admin/invites). */
export interface AdminInvite {
  email: string;
  invited_at: string;
  invited_by: string | null;
  signed_up: boolean;
}

/** One account with its limits and spend (GET /api/admin/users); amounts are decimal strings. */
export interface AdminUser {
  id: string;
  email: string;
  created_at: string;
  /** effective: includes founding admins */
  is_admin: boolean;
  is_founding_admin: boolean;
  disabled: boolean;
  daily_cap_usd: string;
  daily_cap_is_default: boolean;
  monthly_cap_usd: string | null;
  monthly_cap_is_default: boolean;
  spent_today_usd: string;
  spent_month_usd: string;
}

/** Fields left out stay as they are; a cap of null goes back to the default. */
export interface AdminUserPatch {
  is_admin?: boolean;
  disabled?: boolean;
  daily_cap_usd?: number | null;
  monthly_cap_usd?: number | null;
}

export const listInvites = async () => (await api<{ invites: AdminInvite[] }>("/api/admin/invites")).invites;

export const addInvite = (email: string) => api<AdminInvite>("/api/admin/invites", { method: "POST", body: { email } });

export const removeInvite = (email: string) =>
  api<void>(`/api/admin/invites/${encodeURIComponent(email)}`, { method: "DELETE" });

export const listUsers = async () => (await api<{ users: AdminUser[] }>("/api/admin/users")).users;

export const updateUser = (id: string, patch: AdminUserPatch) =>
  api<AdminUser>(`/api/admin/users/${encodeURIComponent(id)}`, { method: "PATCH", body: patch });

/** One organisation with its totals and spend (GET /api/admin/organisations); amounts are
 * decimal strings, and a total of null means no organisation limit. */
export interface AdminOrganisation {
  id: string;
  name: string;
  members: number;
  admins: string[];
  /** every admin is disabled */
  no_working_admin: boolean;
  /** who can be made admin: filled only while no_working_admin */
  enabled_members: { id: string; email: string }[];
  daily_cap_usd: string | null;
  monthly_cap_usd: string | null;
  spent_today: string;
  spent_this_month: string;
}

/** Fields left out stay as they are; null clears the total (no organisation limit). */
export interface AdminOrganisationPatch {
  daily_cap_usd?: string | null;
  monthly_cap_usd?: string | null;
}

export const listOrganisations = async () =>
  (await api<{ organisations: AdminOrganisation[] }>("/api/admin/organisations")).organisations;

export const updateOrganisation = (id: string, patch: AdminOrganisationPatch) =>
  api<AdminOrganisation>(`/api/admin/organisations/${encodeURIComponent(id)}`, { method: "PATCH", body: patch });

/** Only for an organisation with no working admin. */
export const makeOrganisationAdmin = (id: string, userId: string) =>
  api<AdminOrganisation>(`/api/admin/organisations/${encodeURIComponent(id)}/admins`, {
    method: "POST",
    body: { user_id: userId },
  });
