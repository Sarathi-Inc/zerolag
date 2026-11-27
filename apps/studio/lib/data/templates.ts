import { SAMPLE_INTEGRATIONS, SAMPLE_TEMPLATES } from "../sample/templates";
import { clone, delay } from "./delay";
import type { Integration, Template } from "./types";

export async function listTemplates(): Promise<Template[]> {
  await delay();
  return clone(SAMPLE_TEMPLATES);
}
export async function listIntegrations(): Promise<Integration[]> {
  await delay();
  return clone(SAMPLE_INTEGRATIONS);
}
