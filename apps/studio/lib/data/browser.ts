import { DEFAULT_BROWSER, SAMPLE_BROWSER, SAMPLE_BROWSER_RUNS } from "../sample/browser";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { BrowserSettings, Run } from "./types";

export async function getBrowserSettings(agentId: string): Promise<BrowserSettings> {
  await delay();
  return clone(useStudio.getState().browser[agentId] ?? SAMPLE_BROWSER[agentId] ?? DEFAULT_BROWSER);
}

export async function saveBrowserSettings(agentId: string, b: BrowserSettings): Promise<void> {
  useStudio.getState().setBrowser(agentId, clone(b));
}

export async function listBrowserRuns(agentId: string): Promise<Run[]> {
  await delay();
  return clone(SAMPLE_BROWSER_RUNS[agentId] ?? []);
}
