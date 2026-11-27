import { LEVEL1_TEMPLATES } from "../sample/templates";
import { clone, delay } from "./delay";
import type { Template } from "./types";

export async function listTemplates(): Promise<Template[]> {
  await delay();
  return clone(LEVEL1_TEMPLATES);
}
