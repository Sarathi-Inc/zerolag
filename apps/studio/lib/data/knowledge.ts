import { SAMPLE_SOURCES } from "../sample/knowledge";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { AddSourceInput, KnowledgeSource } from "./types";

export async function listSources(agentId: string): Promise<KnowledgeSource[]> {
  await delay();
  const s = useStudio.getState();
  const all = [...(SAMPLE_SOURCES[agentId] ?? []), ...(s.addedSources[agentId] ?? [])];
  return clone(all.filter((x) => !s.removedSourceIds.includes(x.id)));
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
  return clone(source);
}

export async function removeSource(_agentId: string, id: string): Promise<void> {
  await delay();
  useStudio.getState().removeSourceFrom(id);
}
