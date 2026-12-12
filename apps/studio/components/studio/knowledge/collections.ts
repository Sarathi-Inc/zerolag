import type { KnowledgeBase, KnowledgeDocument, OntologyState, Suggestion } from "@/lib/knowledge";
import { isBaseType } from "./ontology-view";

export const NO_READER = "No agent reads it yet";
export const NO_READER_HINT = "No agent reads it yet. Choose it in an agent's Role or Setup.";

export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** "Read by A, B" or the warning that nothing reads it. */
export function readersLine(kb: Pick<KnowledgeBase, "read_by">): string {
  const names = (kb.read_by ?? []).map((r) => r.name);
  return names.length ? `Read by ${names.join(", ")}` : NO_READER;
}

/** The collection the page shows: the one named in the address when it exists, else the first. */
export function selectedBase(bases: Pick<KnowledgeBase, "id">[], wanted: string | null): string | null {
  if (wanted && bases.some((b) => b.id === wanted)) return wanted;
  return bases[0]?.id ?? null;
}

/** The documents a collection counts: uploads still waiting are not documents yet. */
export const documentCount = (docs: Pick<KnowledgeDocument, "job">[]) => docs.filter((d) => !d.job).length;

/** "3 documents, 1 still being read". */
export function collectionMeta(docs: Pick<KnowledgeDocument, "job" | "status">[]): string {
  const reading = docs.filter((d) => d.status === "queued" || d.status === "running").length;
  const base = plural(documentCount(docs), "document");
  return reading ? `${base}, ${reading} still being read` : base;
}

export interface TermsSummary {
  count: number;
  chips: string[];
  more: number;
  suggestions: number;
}

/** What the Company terms card shows: the active version's terms (the company's own first), a few
 *  of their names, and how many suggestions wait for review. */
export function termsSummary(state: Pick<OntologyState, "ontology">, suggestions: Pick<Suggestion, "status">[], shown = 5): TermsSummary {
  const names = state.ontology.entity_types.map((t) => t.name);
  const own = names.filter((n) => !isBaseType(n));
  const ordered = [...own, ...names.filter((n) => isBaseType(n))];
  const chips = ordered.slice(0, shown);
  return {
    count: names.length,
    chips,
    more: Math.max(0, names.length - chips.length),
    suggestions: suggestions.filter((s) => s.status === "open").length,
  };
}
