import { SAMPLE_MEMORY, SAMPLE_MEMORY_POLICY } from "../sample/memory";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { MemoryEntry, MemoryPolicy } from "./types";

const current = (agentId: string): MemoryEntry[] => useStudio.getState().memoryBy[agentId] ?? SAMPLE_MEMORY[agentId] ?? [];

export async function listMemory(agentId: string): Promise<MemoryEntry[]> {
  await delay();
  return clone(current(agentId));
}

export async function getMemoryPolicy(agentId: string): Promise<MemoryPolicy> {
  await delay();
  return clone(useStudio.getState().memoryPolicyBy[agentId] ?? SAMPLE_MEMORY_POLICY);
}

export async function setMemoryPolicy(agentId: string, patch: Partial<MemoryPolicy>): Promise<void> {
  await delay();
  const base = useStudio.getState().memoryPolicyBy[agentId] ?? SAMPLE_MEMORY_POLICY;
  useStudio.getState().setMemoryPolicyOf(agentId, { ...base, ...patch });
}

export async function updateMemory(agentId: string, id: string, text: string): Promise<void> {
  await delay();
  useStudio.getState().setMemoryOf(agentId, current(agentId).map((m) => (m.id === id ? { ...m, text } : m)));
}

export async function deleteMemory(agentId: string, id: string): Promise<void> {
  await delay();
  useStudio.getState().setMemoryOf(agentId, current(agentId).filter((m) => m.id !== id));
}
