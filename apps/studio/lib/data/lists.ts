import { SAMPLE_ACTIVITY } from "../sample/activity";
import { SAMPLE_MEMORY, SAMPLE_MEMORY_POLICY } from "../sample/memory";
import { SAMPLE_SCHEDULES } from "../sample/schedules";
import { SAMPLE_SKILLS } from "../sample/skills";
import { SAMPLE_TOOLS } from "../sample/tools";
import { SAMPLE_VERSIONS } from "../sample/versions";
import { clone, delay } from "./delay";
import type { MemoryEntry, MemoryPolicy, Run, Schedule, Skill, Tool, Version } from "./types";

async function byAgent<T>(table: Record<string, T[]>, agentId: string): Promise<T[]> {
  await delay();
  return clone(table[agentId] ?? []);
}

export const listTools = (agentId: string): Promise<Tool[]> => byAgent(SAMPLE_TOOLS, agentId);
export const listSkills = (agentId: string): Promise<Skill[]> => byAgent(SAMPLE_SKILLS, agentId);
export const listMemory = (agentId: string): Promise<MemoryEntry[]> => byAgent(SAMPLE_MEMORY, agentId);
export const listSchedules = (agentId: string): Promise<Schedule[]> => byAgent(SAMPLE_SCHEDULES, agentId);
export const listActivity = (agentId: string): Promise<Run[]> => byAgent(SAMPLE_ACTIVITY, agentId);
export const listVersions = (agentId: string): Promise<Version[]> => byAgent(SAMPLE_VERSIONS, agentId);

export async function getMemoryPolicy(): Promise<MemoryPolicy> {
  await delay();
  return clone(SAMPLE_MEMORY_POLICY);
}
