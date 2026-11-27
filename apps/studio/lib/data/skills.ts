import { SAMPLE_SKILLS } from "../sample/skills";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Skill, SkillInput } from "./types";

export async function listSkills(agentId: string): Promise<Skill[]> {
  await delay();
  const s = useStudio.getState();
  const all = [...(SAMPLE_SKILLS[agentId] ?? []), ...(s.addedSkills[agentId] ?? [])];
  return clone(all.map((k) => ({ ...k, ...s.skillOverrides[k.id] })));
}

export async function saveSkill(agentId: string, input: SkillInput, id?: string): Promise<void> {
  await delay();
  const st = useStudio.getState();
  if (id) {
    st.patchSkill(id, { ...input });
    return;
  }
  st.addSkillTo(agentId, {
    id: `skill-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
    version: "1.0",
    status: "enabled",
    enabled: true,
    ...input,
  });
}

export async function setSkillEnabled(id: string, enabled: boolean): Promise<void> {
  await delay();
  useStudio.getState().patchSkill(id, { enabled, status: enabled ? "enabled" : "paused" });
}
