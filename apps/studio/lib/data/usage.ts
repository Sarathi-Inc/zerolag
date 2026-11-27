import { SAMPLE_MODELS, sampleBreakdown, sampleNotifications, sampleUsage } from "../sample/usage";
import { clone, delay } from "./delay";
import type { Model, Notification, UsageBreakdown, UsageSummary } from "./types";

export async function getUsage(): Promise<UsageSummary> {
  await delay();
  return sampleUsage();
}
export async function getUsageBreakdown(): Promise<UsageBreakdown> {
  await delay();
  return sampleBreakdown();
}
export async function listModels(): Promise<Model[]> {
  await delay();
  return clone(SAMPLE_MODELS);
}
export async function listNotifications(): Promise<Notification[]> {
  await delay();
  return sampleNotifications();
}
