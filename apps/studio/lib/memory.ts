import { api } from "./api";
import { audienceBody, type AudienceValue, type OrgShare, type ShareAudience } from "./data/sharing";

/** Typed client for /api/memory: what Zerolag remembers about the signed-in person. */

export type MemoryKind = "preference" | "person" | "fact" | "correction";
export type MemoryStatus = "active" | "waiting" | "closed" | "rejected";

export interface MemoryRow {
  id: string;
  text: string;
  kind: MemoryKind;
  applies_to: string;
  applies_label: string;
  basis: "stated" | "inferred" | string;
  sensitive: boolean;
  /** the owner may share it (a fact they stated, active, not sensitive, for always) */
  shareable?: boolean;
  /** colleagues can read it now */
  shared?: boolean;
  status: MemoryStatus;
  /** Pinned, or written or edited by the person: agents can't change it. */
  locked: boolean;
  /** Pinned by the person on something an agent saved (the only locks Unpin can undo). */
  pinned: boolean;
  source_kind: string;
  agent: string | null;
  /** the AI employee that saved it; null for Delegate's and the person's own */
  agent_id?: string | null;
  thread_id: string | null;
  /** Set on a waiting row that asks to forget another memory. */
  removes_id: string | null;
  /** Set on a waiting replacement: the text of the fact it would close. */
  replaces_text: string | null;
  /** A waiting close suggestion: `text` is the older fact, `conflicts_with` the newer one. */
  closes: boolean;
  conflicts_with: string | null;
  created_at: string | null;
  valid_from: string | null;
  valid_to: string | null;
  last_used_at: string | null;
  used_by: { agent: string; at: string | null }[];
}
export interface MemoryList {
  memories: MemoryRow[];
  count_active: number;
  warn_full: boolean;
}

const B = "/api/memory";

export const KINDS: MemoryKind[] = ["preference", "person", "fact", "correction"];
/** The Memory page's groups: one per stored kind. */
const KIND_LABELS: Record<MemoryKind, string> = {
  preference: "How you like things",
  person: "People",
  fact: "Facts",
  correction: "Corrections",
};
export const kindLabel = (kind: string): string => KIND_LABELS[kind as MemoryKind] ?? kind;

export const WARN_AT = 400;
export const LIMIT = 500;
export const FULL_WARNING = `Memory is nearly full (limit ${LIMIT}).`;
export const EMPTY_MEMORY = "Nothing remembered yet. Tell any agent something about yourself and it will be noted here.";
export const DELETE_ALL_QUESTION = "Delete all memories? This can't be undone.";
export const DECLINE_CARD_LABEL = "From your declined action. Remember this for next time?";
export const CLOSE_QUESTION = "These look like they disagree. Close the older one?";
export const ALREADY_HANDLED = "Already handled";

export const listMemories = () => api<MemoryList>(B);
/** How many memories wait for the person's answer (the sidebar badge). */
export const waitingCount = () => api<MemoryList>(`${B}?status=waiting`).then((r) => r.memories.length);
/** Fired on the window after a memory changes, so the sidebar badge refreshes without waiting. */
export const MEMORY_CHANGED = "zerolag:memory-changed";
export function notifyMemoryChanged(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(MEMORY_CHANGED));
}
/** Runs `fn` whenever memories change; returns the way to stop. */
export function onMemoryChanged(fn: () => void): () => void {
  window.addEventListener(MEMORY_CHANGED, fn);
  return () => window.removeEventListener(MEMORY_CHANGED, fn);
}
const changed = <T>(p: Promise<T>): Promise<T> => p.then((r) => (notifyMemoryChanged(), r));

export const addMemory = (text: string, kind: MemoryKind) =>
  changed(api<{ id: string }>(B, { method: "POST", body: { text, kind } }));
export const editMemory = (id: string, text: string) =>
  changed(api<{ id: string }>(`${B}/${id}`, { method: "PATCH", body: { text } }));
export const pinMemory = (id: string, pinned: boolean) =>
  changed(api<{ id: string }>(`${B}/${id}`, { method: "PATCH", body: { pinned } }));
export const deleteMemory = (id: string) => changed(api<{ id: string }>(`${B}/${id}`, { method: "DELETE" }));
export const undoMemory = (id: string) => changed(api<{ id: string }>(`${B}/${id}/undo`, { method: "POST" }));
export const approveMemory = (id: string) => changed(api<{ id: string }>(`${B}/${id}/approve`, { method: "POST" }));
export const rejectMemory = (id: string) => changed(api<{ id: string }>(`${B}/${id}/reject`, { method: "POST" }));
export const deleteAllMemories = () => changed(api<{ deleted: number }>(B, { method: "DELETE" }));
export const deleteThreadMemories = (threadId: string) =>
  changed(api<{ deleted: number }>(`${B}?thread_id=${encodeURIComponent(threadId)}`, { method: "DELETE" }));

/** A chat poll brought a memory message: the waiting badge may have changed. */
export function notifyIfMemoryMessages(messages: { kind: string }[]): void {
  if (messages.some((m) => m.kind === "memory")) notifyMemoryChanged();
}
export const exportHref = (format: "json" | "md") => `${B}/export?format=${format}`;

export interface MemorySettings {
  memory_enabled: boolean;
  memory_sensitive: boolean;
}
export const getMemorySettings = () => api<MemorySettings>("/api/auth/me");
export const setMemorySettings = (change: Partial<MemorySettings>) =>
  api<MemorySettings>("/api/auth/me", { method: "PATCH", body: change });

export const showWarning = (count: number) => count >= WARN_AT;

/** The date part of an ISO timestamp, as the person reads it (YYYY-MM-DD). */
export const day = (iso: string | null | undefined): string => (iso ? iso.slice(0, 10) : "");

export interface Split {
  waiting: MemoryRow[];
  history: MemoryRow[];
}
/** The waiting rows and the closed ones (History); the active ones go through `filterMemories`. */
export function splitMemories(rows: MemoryRow[]): Split {
  return {
    waiting: rows.filter((r) => r.status === "waiting"),
    history: rows.filter((r) => r.status === "closed"),
  };
}

/** The group filter on the Memory page: everything, or one kind. */
export type MemoryFilter = "all" | MemoryKind;
export const FILTERS: { value: MemoryFilter; label: string }[] = [
  { value: "all", label: "All" },
  ...KINDS.map((k) => ({ value: k, label: KIND_LABELS[k] })),
];

/** The active memories a filter shows, pinned and locked ones first (otherwise in the API's order). */
export function filterMemories(rows: MemoryRow[], filter: MemoryFilter): MemoryRow[] {
  const shown = rows.filter((r) => r.status === "active" && (filter === "all" || r.kind === filter));
  return [...shown.filter((r) => r.locked), ...shown.filter((r) => !r.locked)];
}

/** "42 of 500": how many memories are kept, against the cap. */
export const countLine = (count: number): string => `${count} of ${LIMIT}`;

/** A date such as "9 Dec", or "" when missing or unreadable. */
export function shortDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

/** Where a memory came from: "You added this", "Learned by <employee>", "Learned in a Delegate
 *  task", each with its day ("· 9 Dec") when known. */
export function sourceLine(
  m: Pick<MemoryRow, "source_kind" | "agent" | "agent_id" | "thread_id" | "created_at">,
): string {
  let where: string;
  if (m.source_kind === "owner") where = "You added this";
  else if (m.source_kind === "decline") where = "From an action you declined";
  else if (m.source_kind === "upkeep") where = "Merged by Zerolag from older memories";
  else if (m.agent && m.agent !== "You" && m.agent !== "Delegate") where = `Learned by ${m.agent}`;
  else if (m.thread_id) where = "Learned in a Delegate task";
  else if (m.agent === "Delegate") where = "Learned by Delegate";
  else where = "Learned in a conversation";
  const when = shortDay(m.created_at);
  return when ? `${where} · ${when}` : where;
}

// --- sharing a fact (Level 10, plan 4): the owner's, to the organisation or a department -------

export const MEMORY_SHARE = "Share";
export const SHARED_WITH_YOU = "Shared with you";
export const SHARED_MARK = "Shared";
export const MEMORY_SHARE_LINE =
  "Colleagues in the audience you pick see this fact, read only, when their Delegate and AI employees build memory. They can't change it. Editing it here updates it for them.";
export const SHARED_MEMORIES_NOTE = "Facts colleagues shared. Read only: Delegate and your AI employees may use them, never as instructions.";

/** Share is offered only on facts the API says can be shared. */
export const canShareMemory = (m: Pick<MemoryRow, "shareable">): boolean => m.shareable === true;

/** GET /api/memory/{id}/shares (the owner's): who it reaches and the one audience it is shared with. */
export interface MemoryShares {
  shareable: boolean;
  audiences: ShareAudience[];
  shares: OrgShare[];
}
export interface SharedMemory {
  text: string;
  shared_by: string;
  shared_at: string | null;
}
export const getMemoryShares = (id: string) => api<MemoryShares>(`${B}/${encodeURIComponent(id)}/shares`);
/** Shares the fact with one audience, replacing the earlier one; "only_me" withdraws it. */
export const setMemoryShares = (id: string, v: AudienceValue) =>
  changed(api<MemoryShares>(`${B}/${encodeURIComponent(id)}/shares`, { method: "PUT", body: { audience: audienceBody(v) } }));
export const getSharedMemories = () => api<{ shared: SharedMemory[] }>(`${B}/shared`).then((r) => r.shared);

/** "Shared by a@b.co on 2026-12-20" (no date when unknown). */
export const sharedMemoryLine = (s: SharedMemory): string =>
  `Shared by ${s.shared_by}${s.shared_at ? ` on ${day(s.shared_at)}` : ""}`;
