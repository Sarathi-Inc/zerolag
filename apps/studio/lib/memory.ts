import { api } from "./api";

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
const KIND_LABELS: Record<MemoryKind, string> = {
  preference: "Preferences",
  person: "People",
  fact: "Facts",
  correction: "Corrections",
};
export const kindLabel = (kind: string): string => KIND_LABELS[kind as MemoryKind] ?? kind;
const KIND_NAMES: Record<MemoryKind, string> = {
  preference: "Preference",
  person: "Person",
  fact: "Fact",
  correction: "Correction",
};
export const kindName = (kind: string): string => KIND_NAMES[kind as MemoryKind] ?? kind;
export const appliesLabel = (m: Pick<MemoryRow, "applies_label">): string => m.applies_label;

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
  active: { kind: MemoryKind; rows: MemoryRow[] }[];
  history: MemoryRow[];
}
/** Waiting rows first, the active ones grouped by kind (empty groups left out), then closed ones. */
export function splitMemories(rows: MemoryRow[]): Split {
  return {
    waiting: rows.filter((r) => r.status === "waiting"),
    active: KINDS.map((kind) => ({ kind, rows: rows.filter((r) => r.status === "active" && r.kind === kind) })).filter(
      (g) => g.rows.length > 0,
    ),
    history: rows.filter((r) => r.status === "closed"),
  };
}
