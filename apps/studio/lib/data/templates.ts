import { LEVEL1_TEMPLATES, SAMPLE_INTEGRATIONS } from "../sample/templates";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Integration, Template } from "./types";

export async function listTemplates(): Promise<Template[]> {
  await delay();
  return clone(LEVEL1_TEMPLATES);
}
export async function listIntegrations(): Promise<Integration[]> {
  await delay();
  const session = useStudio.getState().connectedIntegrations;
  return clone(SAMPLE_INTEGRATIONS).map((x) => ({ ...x, connected: x.connected || session.includes(x.id) }));
}
export async function connectIntegration(id: string): Promise<void> {
  await delay();
  useStudio.getState().connectIntegration(id);
}
