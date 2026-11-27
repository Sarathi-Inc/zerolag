import { SAMPLE_DEPLOYMENTS } from "../sample/deploy";
import { clone, delay } from "./delay";
import type { Deployment } from "./types";

/** null when the agent has not been deployed. */
export async function getDeployment(agentId: string): Promise<Deployment | null> {
  await delay();
  const d = SAMPLE_DEPLOYMENTS[agentId];
  return d ? clone(d) : null;
}
