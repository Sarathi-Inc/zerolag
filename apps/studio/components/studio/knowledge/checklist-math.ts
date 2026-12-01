import type { AgentKnowledge, ChecklistDocument } from "@/lib/knowledge";

export interface Summary {
  used: number;
  total: number;
  bases: number;
}

/** Only documents that are finished (indexed) count; a switch that is off, or a base that is off, takes its documents out of use. */
export function summarize(k: Pick<AgentKnowledge, "own" | "connected">): Summary {
  let used = 0;
  let total = 0;
  let bases = 0;
  const count = (docs: ChecklistDocument[], baseOn: boolean) => {
    const ready = docs.filter((d) => d.status === "ready");
    const on = baseOn ? ready.filter((d) => d.enabled).length : 0;
    total += ready.length;
    used += on;
    if (on > 0) bases += 1;
  };
  if (k.own) count(k.own.documents, true);
  for (const c of k.connected) count(c.documents, c.enabled);
  return { used, total, bases };
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export function summaryLine(s: Summary): string {
  if (s.total === 0) return "No documents are ready yet";
  return `Using ${s.used} of ${plural(s.total, "document", "documents")} from ${plural(s.bases, "knowledge base", "knowledge bases")}`;
}

export function withDocument(k: AgentKnowledge, id: string, enabled: boolean): AgentKnowledge {
  const set = (docs: ChecklistDocument[]) => docs.map((d) => (d.id === id ? { ...d, enabled } : d));
  return {
    ...k,
    own: k.own ? { ...k.own, documents: set(k.own.documents) } : null,
    connected: k.connected.map((c) => ({ ...c, documents: set(c.documents) })),
  };
}

export function withConnection(k: AgentKnowledge, kbId: string, enabled: boolean): AgentKnowledge {
  return { ...k, connected: k.connected.map((c) => (c.id === kbId ? { ...c, enabled } : c)) };
}

/** Applies a change at once, then keeps it, or puts the old state back and reports the error. */
export async function optimistic<T>(
  get: () => T,
  set: (v: T) => void,
  next: (v: T) => T,
  call: () => Promise<unknown>,
  onError: (err: unknown) => void,
): Promise<void> {
  const before = get();
  set(next(before));
  try {
    await call();
  } catch (err) {
    set(before);
    onError(err);
  }
}
