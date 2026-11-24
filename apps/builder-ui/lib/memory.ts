// Memory and knowledge (#219): what agents remember about you, and the documents they search.

export interface Memory {
  id: string;
  agent_id: string;
  category: string;
  content: string;
  source: "agent" | "user" | "import";
  status: "active" | "pending_confirmation";
  confidence: number | null;
  execution_id: string | null;
  created_at: string;
  updated_at: string;
  corrected_at: string | null;
  expires_at: string;
}

export interface DocVersion {
  version: number;
  filename: string | null;
  media_type: string | null;
  size_bytes: number;
  status: string;
  error: { reason?: string; detail?: string } | null;
  quarantined: boolean;
  chunks: number | null;
  created_at: string;
  ready_at: string | null;
}

export interface Source {
  id: string;
  name: string;
  key: string | null;
  everyone: boolean;
  readers: string[];
  created_by: string;
  active_version: number | null;
  status: string;
  created_at: string;
  versions?: DocVersion[];
}

/** Memories grouped by the agent that keeps them, agents in name order. */
export function byAgent(memories: Memory[]): [string, Memory[]][] {
  const groups = new Map<string, Memory[]>();
  for (const m of memories) groups.set(m.agent_id, [...(groups.get(m.agent_id) ?? []), m]);
  return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b));
}

/** Where a document's ingestion is, as a person would say it. */
export function versionText(v: DocVersion): string {
  if (v.status === "ready") return `Ready${v.chunks != null ? ` (${v.chunks} passages)` : ""}`;
  if (v.status === "failed") {
    const why = v.error?.detail ?? v.error?.reason ?? "it couldn't be read";
    return v.quarantined ? `Refused: ${why}` : `Failed: ${why}`;
  }
  return "Processing…";
}

/** Still being processed: worth checking again. */
export function processing(v: DocVersion): boolean {
  return !["ready", "failed", "deleted", "deleting"].includes(v.status);
}

/** The Content-Type to upload a file with: the browser's, or from its extension. */
export function mediaType(file: { name: string; type: string }): string {
  if (file.type) return file.type;
  const ext = file.name.toLowerCase().split(".").pop() ?? "";
  return (
    { md: "text/markdown", txt: "text/plain", csv: "text/csv", pdf: "application/pdf" }[ext] ??
    "application/octet-stream"
  );
}
