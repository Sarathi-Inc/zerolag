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

/**
 * Applies a change at once, then keeps it, or undoes only that change (`revert`, applied to the
 * latest state so other switches' changes survive) and reports the error. Returns whether it stuck.
 */
export async function optimistic<T>(
  get: () => T,
  set: (v: T) => void,
  apply: (v: T) => T,
  revert: (v: T) => T,
  call: () => Promise<unknown>,
  onError: (err: unknown) => void,
): Promise<boolean> {
  set(apply(get()));
  try {
    await call();
    return true;
  } catch (err) {
    set(revert(get()));
    onError(err);
    return false;
  }
}

/** Keys of switches whose request has not finished. A switch with a key here is disabled. */
export class InFlight {
  private keys = new Set<string>();
  /** Returns false if the key is already pending. */
  start(key: string): boolean {
    if (this.keys.has(key)) return false;
    this.keys.add(key);
    return true;
  }
  end(key: string) {
    this.keys.delete(key);
  }
  has(key: string) {
    return this.keys.has(key);
  }
  get busy() {
    return this.keys.size > 0;
  }
}
