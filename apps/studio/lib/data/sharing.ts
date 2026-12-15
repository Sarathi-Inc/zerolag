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
}

/** A new invite link: `url` is shown now and never again. */
export interface NewInviteLink {
  id: string;
  url: string;
  expiresAt: string;
}

export type InviteState = "ok" | "expired" | "used" | "cancelled" | "own" | "employee" | "full";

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
export type SharedProject = ProjectSummary & { ownerEmail: string };

/** Shown in the Share dialog. */
export const SHARE_NOTE =
  "Anyone who opens this link while signed in can help with this agent. It works once and expires in 7 days.";

const base = (id: string) => `/api/projects/${encodeURIComponent(id)}`;

export const getSharing = (projectId: string) => api<Sharing>(`${base(projectId)}/sharing`);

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
