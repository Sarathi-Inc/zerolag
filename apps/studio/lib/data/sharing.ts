import { api } from "../api";
import type { ProjectAccess, ProjectSummary } from "./types";

/** Someone the owner shared an agent with. */
export interface Collaborator {
  userId: string;
  email: string;
  addedAt: string;
}

/** An invite link nobody has used yet (links can no longer be made; old ones may still be listed). */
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
  Partial<Pick<ProjectSummary, "updatedAt" | "messageCount">> & {
    ownerEmail: string;
    isEmployee: boolean;
    access?: "use" | "edit" | "collaborator";
    /** a chat or io agent shared for use: what its Try page needs, or null while it can't be tried */
    tryPage?: SharedTryPage | null;
  };

/** The Try page of a chat or io agent shared with the person for use. */
export interface SharedTryPage {
  template: "chat" | "io";
  hasMemory: boolean;
}

/** The banner on the Try page of an agent shared with the person: the session is theirs. */
export const SHARED_TRY_BANNER = "Your own test session. It runs on your account.";

/** The Share dialog's line for an AI employee: collaborators test it in helper mode. */
export const SHARE_NOTE_EMPLOYEE =
  "Collaborators test this AI employee in their own conversation. It doesn't remember you there, and anything in your apps waits for your approval. Their costs stay on your account, up to the daily helper allowance.";

/** The note under "Outside your organisation": what collaborators from outside may still do. */
export const outsideNote = (employee: boolean) =>
  employee ? SHARE_NOTE_EMPLOYEE : "They can test, change and improve this agent with you. Its costs stay on your account.";

/** Under the Share dialog's title; `usable`: a built chat or io agent, which can also be shared
 *  for people to try. */
export const shareDescription = (employee: boolean, usable = false) =>
  employee
    ? "Share this AI employee with your organisation, and add colleagues who can change it with you."
    : usable
      ? "Share this agent with your organisation to try, and add colleagues who can change it with you."
      : "Add colleagues from your organisation who can change this agent with you.";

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

/** A chat or io agent shared with the person for use only (its Try page is theirs), or null. */
export async function loadSharedAgent(projectId: string): Promise<SharedProject | null> {
  const rows = await listSharedProjects();
  return rows.find((r) => r.id === projectId && r.access === "use" && !r.isEmployee) ?? null;
}

type WithAccess = { access?: ProjectAccess } | null | undefined;

/** The signed-in person's role on the agent (owner when the project carries no access). */
export const projectRole = (draft: WithAccess): ProjectAccess["role"] => draft?.access?.role ?? "owner";

/** Whether the signed-in person is a co-editor of this agent (an organisation colleague). */
export const isEditor = (draft: WithAccess) => projectRole(draft) === "editor";

/** Whether the signed-in person helps with this agent rather than owns it: a collaborator from
 *  outside or a co-editor. Owner-only controls hide for both; an editor can do more (see isEditor). */
export const isCollaborator = (draft: WithAccess) => projectRole(draft) !== "owner";

// --- Co-editors (Level 10): colleagues who change an agent with the owner ----------------------

export const COEDITORS_TITLE = "Co-editors";
export const COEDITOR_PLACEHOLDER = "Colleague's email";
export const COEDITOR_LINE = "Co-editors change it through the builder and pay for their own building and tests.";
export const OUTSIDE_TITLE = "Outside your organisation";
export const CAN_EDIT_BADGE = "Can edit";
export const NO_COEDITORS = "No co-editors yet.";
export const COEDITOR_LEFT = "Left the organisation";
/** Settings, personal access: what "All agents" reaches. */
export const ALL_AGENTS_REACH = "Your agents and the ones shared with you, at your level.";

/** GET /api/agents/{id}/coeditors (the owner only). `live` is false once the person left the
 *  owner's organisation: they reach nothing, and the owner can remove them. */
export interface Coeditors {
  coeditors: { share_id: string; user_id: string; email: string; live: boolean }[];
  /** collaborators from outside the organisation, until the owner removes them */
  outside: { user_id: string; email: string }[];
}

const coeditorsPath = (id: string) => `/api/agents/${encodeURIComponent(id)}/coeditors`;
export const getCoeditors = (projectId: string) => api<Coeditors>(coeditorsPath(projectId));
export const addCoeditor = (projectId: string, email: string) =>
  api<Coeditors>(coeditorsPath(projectId), { method: "POST", body: { email } });
export const removeCoeditor = (projectId: string, shareId: string) =>
  api<void>(`${coeditorsPath(projectId)}/${encodeURIComponent(shareId)}`, { method: "DELETE" });

/** The person leaves an agent shared with them: a co-editor through coeditors/me, a collaborator
 *  by their own user id. */
export const leaveProject = (projectId: string, role: ProjectAccess["role"], userId: string) =>
  role === "editor" ? api<void>(`${coeditorsPath(projectId)}/me`, { method: "DELETE" }) : removeCollaborator(projectId, userId);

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
  /** each of `knowledge` with its level, sorted by name */
  knowledgeLevels?: KnowledgeLevel[];
}

/** One collection an agent searches, with whose it is. */
export interface KnowledgeLevel {
  name: string;
  group: "personal" | "company" | "department";
  department_id: string | null;
}

export const ONLY_YOU = "Only you";
export const everyoneIn = (organisation: string) => `Everyone in ${organisation}`;
export const LEVEL_LINE = "They can use it on their own apps. Only you can change it.";
/** The same line for a chat or io agent: people it reaches try it on its Try page. */
export const AGENT_LEVEL_LINE = "They can try it in their own test session, on their own account. Only you can change it.";
export const levelLine = (employee: boolean) => (employee ? LEVEL_LINE : AGENT_LEVEL_LINE);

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

/** A collection that reaches fewer people than the share's audience: a personal one, or a
 *  department's when the audience is the organisation or another department. Only you reaches
 *  nobody else, so nothing is narrower than it. */
export function isNarrower(level: KnowledgeLevel, audience: AudienceValue): boolean {
  if (audience === "only_me") return false;
  if (level.group === "personal") return true;
  if (level.group === "department") return audience !== `dep:${level.department_id}`;
  return false;
}

/** What people it is shared with can search through it: the company knowledge it searches, then
 *  its own documents; null when it searches no knowledge. With `levels` and the chosen
 *  `audience`, collections narrower than the share are named instead. `employee` false names
 *  "this agent" (a chat or io agent) instead of "this AI employee". */
export function knowledgeLine(
  names: string[],
  ownDocuments = false,
  levels: KnowledgeLevel[] = [],
  audience: AudienceValue = "only_me",
  employee = true,
): string | null {
  const through = employee ? "this AI employee" : "this agent";
  const narrower = levels.filter((l) => isNarrower(l, audience)).map((l) => l.name);
  if (narrower.length) {
    return `People you share with can search ${list(narrower)} through ${through}, which is narrower than this share.`;
  }
  const all = ownDocuments ? [...names, "its own documents"] : names;
  return all.length ? `People you share with can search ${list(all)} through ${through}.` : null;
}

const agentShares = (id: string) => `/api/agents/${encodeURIComponent(id)}/shares`;
export const getShares = (projectId: string) => api<Shares>(agentShares(projectId));
/** Shares it with one audience for use, replacing the earlier one; "only_me" stops sharing it. */
export const setShareAudience = (projectId: string, v: AudienceValue) =>
  api<Shares>(agentShares(projectId), { method: "PUT", body: { audience: audienceBody(v) } });
export const withdrawShare = (shareId: string) => api<void>(`/api/shares/${encodeURIComponent(shareId)}`, { method: "DELETE" });

// --- Make a copy (Level 10, 2c): your own copy of an agent you own or that is shared with you ---

export const MAKE_A_COPY = "Make a copy";
export const COPY_FAILED = "Zerolag couldn't make a copy — try again.";

/** The sentence after a copy: what it left behind, if anything. */
export const copiedMessage = (notCopied: string[]) => (notCopied.length ? `Copied. Not copied: ${notCopied.join(", ")}.` : "Copied.");

/** POST /api/agents/{id}/copy: the new agent (the person's own) and what wasn't copied. */
export const copyAgent = (projectId: string) =>
  api<{ id: string; notCopied: string[] }>(`/api/agents/${encodeURIComponent(projectId)}/copy`, { method: "POST", body: {} });

/** Who may copy it: the owner, a co-editor, or someone it is shared with for use (not an outside
 *  collaborator: a copy would take it out of the organisation). */
export const canCopy = (role: ProjectAccess["role"] | "use") => role !== "collaborator";

/** A copier that makes one copy: a second call while one is on its way, or after it was made
 *  (the page is moving to the copy), does nothing; a double click must not make, and pay for,
 *  two copies. After a failure it may be tried again. `done` gets the new agent's id and the
 *  sentence to show; `failed` the error. */
export function oneCopyAtATime(
  copy: (projectId: string) => Promise<{ id: string; notCopied: string[] }>,
  done: (id: string, message: string) => void,
  failed: (e: unknown) => void,
): (projectId: string) => Promise<void> {
  let busy = false;
  return async (projectId) => {
    if (busy) return;
    busy = true;
    try {
      const r = await copy(projectId);
      done(r.id, copiedMessage(r.notCopied));
    } catch (e) {
      busy = false;
      failed(e);
    }
  };
}
