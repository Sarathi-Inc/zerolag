import type {
  CollectionAudience,
  CollectionLevel,
  KnowledgeBase,
  KnowledgeDocument,
  OntologyState,
  Suggestion,
} from "@/lib/knowledge";
import type { Organisation } from "@/lib/organisation";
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

// --- yours, company, department and shared collections (Level 10) -----------------------------

export const YOURS = "Yours";
export const COMPANY = "Company";
export const SHARED_WITH_YOU = "Shared with you";
export const READ_ONLY_NOTE = "You can read and search this collection. Its editors change it.";
export const adminOnlyNote = (department: string) =>
  `You manage this collection but aren't in ${department}, so its documents stay hidden.`;
export const sharedBy = (email: string) => `Shared by ${email}`;

type Sectioned = Pick<KnowledgeBase, "group" | "department" | "owner_email">;

/** The list section a collection sits in: Yours, Company, its department's name, or Shared with
 *  you (someone else's personal collection, read or edited). */
export function sectionOf(kb: Sectioned): string {
  if (kb.group === "company") return COMPANY;
  if (kb.group === "department") return kb.department?.name ?? COMPANY;
  return kb.owner_email ? SHARED_WITH_YOU : YOURS;
}

const sectionRank = (kb: Sectioned) =>
  kb.group === "company" ? 1 : kb.group === "department" ? 2 : kb.owner_email ? 3 : 0;

/** The collections in their sections, in order: Yours, Company, departments by name, Shared
 *  with you; by name inside each. */
export function sections<T extends Sectioned & Pick<KnowledgeBase, "name">>(
  bases: T[],
): { key: string; title: string; bases: T[] }[] {
  // Departments are told apart by id, so two with one name (or one called Company) stay apart.
  const keyOf = (kb: T) => `${sectionRank(kb)}:${kb.group === "department" ? (kb.department?.id ?? "") : ""}`;
  const sorted = [...bases].sort(
    (a, b) =>
      sectionRank(a) - sectionRank(b) ||
      sectionOf(a).localeCompare(sectionOf(b)) ||
      keyOf(a).localeCompare(keyOf(b)) ||
      a.name.localeCompare(b.name),
  );
  const out: { key: string; title: string; bases: T[] }[] = [];
  for (const kb of sorted) {
    const key = keyOf(kb);
    const last = out[out.length - 1];
    if (last && last.key === key) last.bases.push(kb);
    else out.push({ key, title: sectionOf(kb), bases: [kb] });
  }
  return out;
}

/** Only the owner of a personal collection shares it (group collections already reach their group). */
export const canShare = (kb: Pick<KnowledgeBase, "group" | "access" | "owner_email">) =>
  kb.group === "personal" && kb.access === "manage" && !kb.owner_email;

/** The small label on an agent checklist entry; null when the API gave no level. */
export function levelLabel(l: CollectionLevel): string | null {
  if (l.group === "personal") return "Personal";
  if (l.group === "company") return COMPANY;
  if (l.group === "department") return l.department?.name ?? null;
  return null;
}

/** A Who can read it choice: "personal", "organisation" or "dep:<department id>". */
export type ReaderValue = string;

/** The create dialog's Who can read it choices: Only you, each department the person is in (by
 *  name), then Everyone at <organisation>. Without an organisation only Only you is offered. */
export function readerOptions(org: Pick<Organisation, "name" | "departments"> | null, userId: string): { value: ReaderValue; label: string }[] {
  const only = { value: "personal", label: "Only you" };
  if (!org) return [only];
  const mine = org.departments
    .filter((d) => !d.is_default && d.member_ids.includes(userId))
    .sort((a, b) => a.name.localeCompare(b.name))
    .map((d) => ({ value: `dep:${d.id}`, label: d.name }));
  return [only, ...mine, { value: "organisation", label: `Everyone at ${org.name}` }];
}

/** The create body's `audience` for a choice. */
export const readerAudience = (v: ReaderValue): CollectionAudience =>
  v.startsWith("dep:") ? { kind: "department", id: v.slice(4) } : v === "organisation" ? { kind: "organisation" } : { kind: "personal" };
