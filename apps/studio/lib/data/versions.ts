import { api } from "../api";
import { SAMPLE_VERSIONS } from "../sample/versions";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { PlanVersion, Version } from "./types";

const current = (agentId: string): Version[] => useStudio.getState().versionsBy[agentId] ?? SAMPLE_VERSIONS[agentId] ?? [];

export async function listVersions(agentId: string): Promise<Version[]> {
  await delay();
  return clone(current(agentId));
}

/** Restoring never rewrites history: it adds a new current version. */
export async function restoreVersion(agentId: string, fromId: string): Promise<Version> {
  await delay();
  const all = current(agentId);
  const from = all.find((v) => v.id === fromId);
  if (!from) throw new Error("Unknown version");
  const n = Math.max(0, ...all.map((v) => Number(v.id.replace(/^v/, "")) || 0)) + 1;
  const next: Version = {
    id: `v${n}`,
    summary: `Restored from ${from.id}: ${from.summary}`,
    author: "Aankit Roy",
    source: "restore",
    createdAt: new Date().toISOString(),
    current: true,
  };
  useStudio.getState().setVersionsOf(agentId, [next, ...all.map((v) => ({ ...v, current: false }))]);
  return clone(next);
}

/** A real agent's plan versions, newest first, each with its latest build. */
export async function listProjectVersions(id: string): Promise<PlanVersion[]> {
  return api<PlanVersion[]>(`/api/projects/${encodeURIComponent(id)}/versions`);
}
