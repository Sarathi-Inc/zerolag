import type { KnowledgeSource } from "../data/types";

export const SAMPLE_SOURCES: Record<string, KnowledgeSource[]> = {
  "customer-support-agent": [
    { id: "src-1", agentId: "customer-support-agent", kind: "file", name: "Product Documentation.pdf", detail: "4.2 MB · 124 pages", status: "indexed" },
    { id: "src-2", agentId: "customer-support-agent", kind: "website", name: "help.acme.com", detail: "323 pages · Auto-sync (daily)", status: "indexed" },
    { id: "src-3", agentId: "customer-support-agent", kind: "file", name: "Returns & Refund Policy.pdf", detail: "1.1 MB · 16 pages", status: "indexed" },
  ],
  "lead-qualifier": [
    { id: "src-4", agentId: "lead-qualifier", kind: "file", name: "Ideal Customer Profile.pdf", detail: "640 KB · 8 pages", status: "needs_attention" },
  ],
};
