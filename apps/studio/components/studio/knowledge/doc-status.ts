import type { KnowledgeDocument, Passage } from "@/lib/knowledge";
import type { Status } from "../status-chip";

export const LOW_QUALITY = "Some pages had little readable text.";
export const REFUSED = "That isn't in the knowledge I have.";

/** The chip a document shows: the status-chip tone and the words people read. */
export function chipFor(doc: Pick<KnowledgeDocument, "status">): { status: Status; label: string } {
  switch (doc.status) {
    case "queued":
      return { status: "waiting", label: "Queued" };
    case "running":
      return { status: "processing", label: "Reading" };
    case "failed":
      return { status: "failed", label: "Failed" };
    default:
      return { status: "indexed", label: "Ready" };
  }
}

/** True while any document is still waiting or being read, so the table keeps refreshing. */
export function hasActive(docs: Pick<KnowledgeDocument, "status">[]): boolean {
  return docs.some((d) => d.status === "queued" || d.status === "running");
}

/** The confirm sentence for deleting a row. A failed row goes alone; a good one takes its older versions. */
export function deleteConfirm(doc: Pick<KnowledgeDocument, "status" | "filename" | "title">): string {
  if (doc.status === "failed") {
    return `This removes only the failed upload of ${doc.filename || doc.title}. An earlier version of the same file, if there is one, stays.`;
  }
  return `This removes ${doc.title} and any earlier versions of it. Agents will stop finding it.`;
}

/** "Plans · page 3", "Plans · Sheet1", or just the document's name. */
export function passageSource(p: Pick<Passage, "document" | "title" | "filename" | "page" | "unit">): string {
  const name = p.document || p.title || p.filename || "Document";
  if (p.page != null) return `${name} · page ${p.page}`;
  if (p.unit) return `${name} · ${p.unit}`;
  return name;
}

/** A date such as "3 Mar 2026", or null when missing or unreadable. */
export function passageDate(p: Pick<Passage, "effective_date" | "date">): string | null {
  const raw = p.effective_date ?? p.date;
  if (!raw) return null;
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}
