import { api, ApiError, redirectToSignIn } from "./api";

/** Typed client for /api/knowledge (ontology included). Shapes follow the API's JSON. */

export interface KnowledgeBase {
  id: string;
  name: string;
  level: "company" | "agent";
  graph_enabled: boolean;
  document_count: number;
  indexed_count: number;
  queued_count: number;
  updated_at: string | null;
  connected_agents: number;
  /** The agents that read it (connected and switched on), by name. */
  read_by: { agent_id: string; name: string }[];
}

export type DocumentStatus = "ready" | "failed" | "queued" | "running";

export interface KnowledgeDocument {
  id: string;
  title: string;
  filename: string;
  status: DocumentStatus;
  error: string | null;
  quality: "ok" | "low" | null;
  pages: number | null;
  cost_usd: number;
  created_at: string;
  /** True for an upload still waiting or failed before it became a document. */
  job?: boolean;
}

/** One file accepted by an upload route (routes.py `_queue`): it is queued, not yet a document. */
export interface QueuedUpload {
  job_id: string;
  filename: string;
  status: "queued";
}

export interface ChecklistDocument extends KnowledgeDocument {
  enabled: boolean;
}

export interface AgentKnowledge {
  agent_id: string;
  own: { id: string; name: string; documents: ChecklistDocument[] } | null;
  connected: { id: string; name: string; enabled: boolean; documents: ChecklistDocument[] }[];
  available: { id: string; name: string; document_count: number }[];
  scope_version: string | number;
}

export interface Passage {
  text: string;
  document?: string;
  title?: string;
  filename?: string;
  page?: number | null;
  unit?: string | null;
  date?: string | null;
  effective_date?: string | null;
  [key: string]: unknown;
}

export interface SearchResult {
  passages: Passage[];
  refused: boolean;
  scope_version: string | number;
}

export interface EntityType {
  name: string;
  description: string;
  aliases: string[];
  attributes: string[];
  examples: string[];
}

export interface RelationType {
  name: string;
  source: string;
  target: string;
  description: string;
}

export interface OntologySummary {
  version: string;
  parent: string | null;
  entity_types: EntityType[];
  relation_types: RelationType[];
}

export interface OntologyVersion {
  version: string;
  parent: string | null;
  created_at: string | null;
  active: boolean;
  base?: boolean;
}

export interface OntologyState {
  active_version: string;
  ontology: OntologySummary;
  versions: OntologyVersion[];
  coverage: {
    by_type: Record<string, number>;
    unmatched: { label: string; count: number; examples: string[] }[];
  };
}

export interface Suggestion {
  id: string;
  kind: string;
  label: string;
  count: number;
  examples: string[];
  status: "open" | "accepted" | "rejected";
  created_at: string;
}

export interface ReviewResult {
  suggestion: Suggestion;
  version?: string;
  active_version?: string;
  requeued?: { document_id: string; filename: string; job_id: string }[];
  not_requeued?: { document_id: string; filename: string; reason: string }[];
  message?: string;
}

// --- upload limits, mirrored from the server (which stays the authority) ---------------------

export const MAX_FILE_BYTES = 50 * 1024 * 1024;
export const MAX_DOCUMENTS = 200;
export const MAX_FILES_PER_UPLOAD = 20;
export const ALLOWED_EXTENSIONS = ["pdf", "docx", "xlsx", "csv", "md", "html", "htm", "txt", "png", "jpg", "jpeg"];

export const TOO_BIG = "This file is larger than 50 MB.";
export const BAD_TYPE = "Zerolag can't read this file type yet.";
export const TOO_MANY_DOCS = "This knowledge base already has 200 documents.";
export const TOO_MANY_FILES = "Upload up to 20 files at a time.";

export interface FileProblem {
  file: File;
  message: string;
}

/**
 * Splits chosen files into those worth sending and those refused, each with its own sentence.
 * `existing` is how many documents the base already holds; a file whose name matches one of
 * `existingNames` replaces it and does not count as a new document.
 */
export function validateFiles(
  files: File[],
  existing = 0,
  existingNames: string[] = [],
): { valid: File[]; invalid: FileProblem[] } {
  const valid: File[] = [];
  const invalid: FileProblem[] = [];
  const known = new Set(existingNames);
  let total = existing;
  for (const file of files) {
    const ext = file.name.includes(".") ? file.name.split(".").pop()!.toLowerCase() : "";
    if (!ALLOWED_EXTENSIONS.includes(ext)) invalid.push({ file, message: BAD_TYPE });
    else if (file.size > MAX_FILE_BYTES) invalid.push({ file, message: TOO_BIG });
    else if (valid.length >= MAX_FILES_PER_UPLOAD) invalid.push({ file, message: TOO_MANY_FILES });
    else if (!known.has(file.name) && total >= MAX_DOCUMENTS) invalid.push({ file, message: TOO_MANY_DOCS });
    else {
      if (!known.has(file.name)) total += 1;
      known.add(file.name);
      valid.push(file);
    }
  }
  return { valid, invalid };
}

// --- calls ---------------------------------------------------------------------------------------

const B = "/api/knowledge";

export const listBases = () => api<KnowledgeBase[]>(`${B}/bases`);
/** The create and patch routes return only the base itself; a new base has nothing yet. */
export const NEW_BASE_DEFAULTS = { indexed_count: 0, queued_count: 0, updated_at: null, connected_agents: 0 } as const;

export const createBase = async (name: string): Promise<KnowledgeBase> => ({
  ...NEW_BASE_DEFAULTS,
  read_by: [],
  ...(await api<Partial<KnowledgeBase>>(`${B}/bases`, { method: "POST", body: { name } })),
}) as KnowledgeBase;
export const updateBase = (id: string, patch: { name?: string; graph_enabled?: boolean }) =>
  api<KnowledgeBase>(`${B}/bases/${id}`, { method: "PATCH", body: patch });
export const deleteBase = (id: string) => api<void>(`${B}/bases/${id}`, { method: "DELETE" });

export const listDocuments = (kbId: string) => api<KnowledgeDocument[]>(`${B}/bases/${kbId}/documents`);
export const dismissUpload = (kbId: string, jobId: string) =>
  api<void>(`${B}/bases/${kbId}/jobs/${jobId}`, { method: "DELETE" });
export const deleteDocument = (id: string) => api<void>(`${B}/documents/${id}`, { method: "DELETE" });

/** Multipart upload with progress (fetch cannot report upload progress, XHR can). */
function upload<T>(path: string, files: File[], onProgress?: (fraction: number) => void): Promise<T> {
  const form = new FormData();
  for (const f of files) form.append("files", f, f.name);
  return sendForm<T>(path, form, onProgress);
}

function sendForm<T>(path: string, form: FormData, onProgress?: (fraction: number) => void): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", path);
    xhr.withCredentials = true;
    xhr.responseType = "text";
    if (onProgress) {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && e.total > 0) onProgress(e.loaded / e.total);
      };
    }
    xhr.onload = () => {
      let data: unknown = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* empty or non-JSON body */
      }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(data as T);
      const d = (data as { detail?: unknown } | null)?.detail;
      const sentence = typeof d === "string" ? d : Array.isArray(d) && (d[0] as { msg?: string })?.msg ? (d[0] as { msg: string }).msg : null;
      if (xhr.status === 401 && typeof window !== "undefined") redirectToSignIn();
      reject(new ApiError(xhr.status, sentence ?? (xhr.statusText || "Something went wrong"), sentence !== null));
    };
    xhr.onerror = () => reject(new ApiError(0, "Couldn't reach Zerolag. Check your connection and try again.", true));
    xhr.send(form);
  });
}

export const uploadDocuments = (kbId: string, files: File[], onProgress?: (fraction: number) => void) =>
  upload<QueuedUpload[]>(`${B}/bases/${kbId}/documents`, files, onProgress);

export const agentKnowledge = (agentId: string) => api<AgentKnowledge>(`${B}/agents/${agentId}`);
export const setConnection = (agentId: string, kbId: string, enabled: boolean) =>
  api<{ kb_id: string; enabled: boolean; scope_version: string | number }>(`${B}/agents/${agentId}/connections/${kbId}`, {
    method: "PUT",
    body: { enabled },
  });
export const setDocumentSwitch = (agentId: string, documentId: string, enabled: boolean) =>
  api<{ document_id: string; enabled: boolean; scope_version: string | number }>(
    `${B}/agents/${agentId}/documents/${documentId}`,
    { method: "PUT", body: { enabled } },
  );
export const uploadAgentDocuments = (agentId: string, files: File[], onProgress?: (fraction: number) => void) =>
  upload<QueuedUpload[]>(`${B}/agents/${agentId}/documents`, files, onProgress);
export const searchBase = (kbId: string, query: string) =>
  api<SearchResult>(`${B}/bases/${kbId}/search`, { method: "POST", body: { query } });
export const searchAgent = (agentId: string, query: string) =>
  api<SearchResult>(`${B}/agents/${agentId}/search`, { method: "POST", body: { query } });

const O = "/api/knowledge/ontology";

export const getOntology = () => api<OntologyState>(O);
export const uploadOntology = (file: File) => {
  const form = new FormData();
  form.append("file", file, file.name);
  return sendForm<{
    version: string;
    active: boolean;
    skipped: string[];
    entity_types: number;
    relation_types: number;
  }>(`${O}/upload`, form);
};
export const draftOntology = (kbId: string) =>
  api<{ version: string; active: boolean; cost_usd: number; ontology: OntologySummary }>(`${O}/draft`, {
    method: "POST",
    body: { kb_id: kbId },
  });
export const activateOntology = (version: string) =>
  api<{ active_version: string }>(`${O}/activate`, { method: "POST", body: { version } });
export const listSuggestions = () => api<Suggestion[]>(`${O}/suggestions`);
export const reviewSuggestion = (
  id: string,
  action: "accept" | "reject",
  ends?: { source?: string; target?: string },
) => api<ReviewResult>(`${O}/suggestions/${id}`, { method: "POST", body: { action, ...ends } });
