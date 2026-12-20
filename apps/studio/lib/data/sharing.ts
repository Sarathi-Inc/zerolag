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

/** A row of GET /api/projects/shared, with who shared it and how: `collaborator` (an invite link)
 *  has the full list row; `use` (shared with the person's organisation or department) has only
 *  id, title, status and the person's own runs this week. */
export type SharedProject = Omit<ProjectSummary, "updatedAt" | "messageCount"> &
  Partial<Pick<ProjectSummary, "updatedAt" | "messageCount">> & { ownerEmail: string; isEmployee: boolean; access?: "use" | "collaborator" };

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

// --- Sharing an AI employee with your organisation or a department (Level 10) -----------------

/** Who an AI employee can be shared with: the organisation (Everyone) or one department. */
export interface ShareAudience {
  kind: "organisation" | "department";
  id: string;
  name: string;
}

/** One share of it, for use. */
export interface OrgShare {
  id: string;
  audience_kind: "organisation" | "department";
  audience_id: string;
  name: string;
  level: "use" | "edit";
}

/** GET /api/agents/{id}/shares (the owner only): who it can reach, who it reaches now, and the
 *  knowledge bases people it reaches will search through it. */
export interface Shares {
  audiences: ShareAudience[];
  shares: OrgShare[];
  knowledge: string[];
  /** the agent's own documents are searchable through it too */
  ownDocuments: boolean;
}

export const ONLY_YOU = "Only you";
export const everyoneIn = (organisation: string) => `Everyone in ${organisation}`;
export const LEVEL_LINE = "They can use it on their own apps. Only you can change it.";

/** A choice's value: "only_me", "organisation" or "dep:<department id>". */
export type AudienceValue = string;

/** The dialog's choices, in order: Only you, Everyone in <organisation>, each department. */
export function audienceOptions(s: Pick<Shares, "audiences">): { value: AudienceValue; label: string }[] {
  return [
    { value: "only_me", label: ONLY_YOU },
    ...s.audiences.map((a) =>
      a.kind === "organisation" ? { value: "organisation", label: everyoneIn(a.name) } : { value: `dep:${a.id}`, label: a.name },
    ),
  ];
}

/** Who it is shared with now (one audience at a time). */
export function currentAudience(s: Pick<Shares, "shares">): AudienceValue {
  const first = s.shares[0];
  if (!first) return "only_me";
  return first.audience_kind === "organisation" ? "organisation" : `dep:${first.audience_id}`;
}

/** The PUT body's `audience` for a choice. */
export const audienceBody = (v: AudienceValue): "only_me" | "organisation" | { department_id: string } =>
  v.startsWith("dep:") ? { department_id: v.slice(4) } : v === "organisation" ? "organisation" : "only_me";

/** Sharing with people it doesn't reach yet is confirmed first; going back to Only you isn't. */
export const needsConfirm = (from: AudienceValue, to: AudienceValue) => to !== "only_me" && to !== from;

function list(names: string[]): string {
  return names.length <= 1 ? (names[0] ?? "") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** What people it is shared with can search through it: the company knowledge it searches, then
 *  its own documents; null when it searches no knowledge. */
export function knowledgeLine(names: string[], ownDocuments = false): string | null {
  const all = ownDocuments ? [...names, "its own documents"] : names;
  return all.length ? `People you share with can search ${list(all)} through this AI employee.` : null;
}

const agentShares = (id: string) => `/api/agents/${encodeURIComponent(id)}/shares`;
export const getShares = (projectId: string) => api<Shares>(agentShares(projectId));
/** Shares it with one audience for use, replacing the earlier one; "only_me" stops sharing it. */
export const setShareAudience = (projectId: string, v: AudienceValue) =>
  api<Shares>(agentShares(projectId), { method: "PUT", body: { audience: audienceBody(v) } });
export const withdrawShare = (shareId: string) => api<void>(`/api/shares/${encodeURIComponent(shareId)}`, { method: "DELETE" });
