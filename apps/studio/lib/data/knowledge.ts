import { SAMPLE_SOURCES } from "../sample/knowledge";
import { useStudio } from "../store";
import { clone, delay, sampleDelayMs } from "./delay";
import type { AddSourceInput, KnowledgeSource, RetrievalSettings } from "./types";

export async function listSources(agentId: string): Promise<KnowledgeSource[]> {
  await delay();
  const s = useStudio.getState();
  const all = [...(SAMPLE_SOURCES[agentId] ?? []), ...(s.addedSources[agentId] ?? [])];
  const shown = all
    .filter((x) => !s.removedSourceIds.includes(x.id))
    .map((x) => ({ ...x, ...s.sourceOverrides[x.id] }));
  // Status persists in the session, so a reload mid-processing must resume the flip.
  for (const x of shown) if (x.status === "processing" || x.status === "syncing") scheduleIndexed(x.id);
  return clone(shown);
}

export async function addSource(agentId: string, input: AddSourceInput): Promise<KnowledgeSource> {
  await delay();
  const source: KnowledgeSource = {
    id: `src-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
    agentId,
    kind: input.kind,
    name: input.name,
    detail: input.detail ?? (input.kind === "website" ? "Crawling pages" : "Reading file"),
    status: "processing",
  };
  useStudio.getState().addSourceTo(agentId, source);
  scheduleIndexed(source.id);
  return clone(source);
}

export async function removeSource(_agentId: string, id: string): Promise<void> {
  await delay();
  useStudio.getState().removeSourceFrom(id);
}

const scheduled = new Set<string>();

/** Processing becomes Indexed after a few sample delays (on the next tick when the delay is 0). Idempotent per source. */
function scheduleIndexed(id: string) {
  if (scheduled.has(id)) return;
  scheduled.add(id);
  setTimeout(() => {
    scheduled.delete(id);
    const st = useStudio.getState();
    if (st.removedSourceIds.includes(id)) return;
    const added = Object.values(st.addedSources).flat().find((x) => x.id === id);
    const detail = added?.kind === "website" ? "Pages indexed · Auto-sync (daily)" : undefined;
    st.patchSource(id, { status: "indexed", ...(detail ? { detail } : {}) });
  }, sampleDelayMs() * 4);
}

export async function resyncSource(id: string): Promise<void> {
  await delay();
  useStudio.getState().patchSource(id, { status: "syncing" });
  scheduleIndexed(id);
}

const DEFAULT_RETRIEVAL: RetrievalSettings = { citations: true, topK: 5 };

export async function getRetrieval(agentId: string): Promise<RetrievalSettings> {
  await delay();
  return clone(useStudio.getState().retrieval[agentId] ?? DEFAULT_RETRIEVAL);
}

export async function saveRetrieval(agentId: string, r: RetrievalSettings): Promise<void> {
  useStudio.getState().setRetrieval(agentId, r);
}
