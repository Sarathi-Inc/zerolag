import { api } from "../api";
import type { ProjectAccess, ProjectSummary } from "./types";

/** Someone the owner shared an agent with. */
export interface Collaborator {
  userId: string;
  email: string;
  addedAt: string;
}

/** An invite link nobody has used yet (its address is shown only once, when it is made). */
export interface OpenInviteLink {
  id: string;
  createdAt: string;
  expiresAt: string;
}

/** GET /api/projects/{id}/sharing (the owner only). */
export interface Sharing {
  collaborators: Collaborator[];
  links: OpenInviteLink[];
  /** what collaborators may cause on this agent each day, "5.00" (the default when IsDefault) */
  helperAllowanceUsd: string;
  helperAllowanceIsDefault: boolean;
  /** the default allowance, "5.00" */
  helperAllowanceDefaultUsd: string;
  /** what collaborators caused on this agent today */
  helpersSpentTodayUsd: string;
}

/** A new invite link: `url` is shown now and never again. */
export interface NewInviteLink {
  id: string;
  url: string;
  expiresAt: string;
}

export type InviteState = "ok" | "expired" | "used" | "cancelled" | "own" | "full";

/** POST /api/invites/preview: what the link leads to. Title, owner and project are null for a
 *  link that expired, was used or was cancelled. */
export interface InvitePreview {
  state: InviteState;
  /** the plain sentence for every state but ok (null when ok) */
  message: string | null;
  agentTitle: string | null;
  ownerEmail: string | null;
  projectId: string | null;
}

/** A row of GET /api/projects/shared: the list row, with who shared it. */
export type SharedProject = ProjectSummary & { ownerEmail: string; isEmployee: boolean };

/** Shown in the Share dialog. */
export const SHARE_NOTE =
  "Anyone who opens this link while signed in can help with this agent. It works once and expires in 7 days.";

/** The Share dialog's line for an AI employee: collaborators test it in helper mode. */
export const SHARE_NOTE_EMPLOYEE =
  "Collaborators test this AI employee in their own conversation. It doesn't remember you there, and anything in your apps waits for your approval. Their costs stay on your account, up to the daily helper allowance.";

/** Under the Share dialog's title. */
export const shareDescription = (employee: boolean) =>
  employee ? SHARE_NOTE_EMPLOYEE : "Collaborators can test, change and improve this agent with you. Its costs stay on your account.";

export const ALLOWANCE_ERROR = "The helper allowance must be between $0 and $1,000.";

/** The allowance field's text: blank is the default (null), else 0 to 1000 with at most two
 *  decimals (a leading "$" is fine). */
export function parseAllowance(text: string): { value: string | null } | { error: string } {
  const t = text.trim().replace(/^\$\s*/, "");
  if (t === "") return { value: null };
  if (!/^\d+(\.\d{1,2})?$/.test(t) || Number(t) > 1000) return { error: ALLOWANCE_ERROR };
  return { value: t };
}

const base = (id: string) => `/api/projects/${encodeURIComponent(id)}`;

export const getSharing = (projectId: string) => api<Sharing>(`${base(projectId)}/sharing`);

/** Sets the daily helper allowance; null goes back to the default. */
export const setHelperAllowance = (projectId: string, value: string | null) =>
  api<Sharing>(`${base(projectId)}/sharing/allowance`, { method: "PUT", body: { helperAllowanceUsd: value } });

export const createInviteLink = (projectId: string) =>
  api<NewInviteLink>(`${base(projectId)}/invite-links`, { method: "POST", body: {} });

export const cancelInviteLink = (projectId: string, linkId: string) =>
  api<void>(`${base(projectId)}/invite-links/${encodeURIComponent(linkId)}`, { method: "DELETE" });

/** The owner removes a collaborator, or a collaborator leaves (their own user id). */
export const removeCollaborator = (projectId: string, userId: string) =>
  api<void>(`${base(projectId)}/collaborators/${encodeURIComponent(userId)}`, { method: "DELETE" });

export const previewInvite = (token: string) =>
  api<InvitePreview>("/api/invites/preview", { method: "POST", body: { token } });

/** Joins the agent; returns its project id. */
export const acceptInvite = (token: string) =>
  api<{ projectId: string }>("/api/invites/accept", { method: "POST", body: { token } }).then((r) => r.projectId);

/** Agents other people shared with me, newest first. */
export const listSharedProjects = () => api<SharedProject[]>("/api/projects/shared");

/** Whether the signed-in person helps with this agent rather than owns it. */
export const isCollaborator = (draft: { access?: ProjectAccess } | null | undefined) =>
  draft?.access?.role === "collaborator";
