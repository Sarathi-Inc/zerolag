import type { BrowserSettings, Run } from "../data/types";
import { ago } from "./time";

export const DEFAULT_BROWSER: BrowserSettings = {
  enabled: false,
  domains: [],
  credentialRefs: [],
  allowDownloads: false,
  allowUploads: false,
  screenshots: true,
  traces: false,
  approvals: { purchases: true, payments: true, forms: true, messages: true },
};

export const SAMPLE_BROWSER: Record<string, BrowserSettings> = {
  "customer-support-agent": {
    ...DEFAULT_BROWSER,
    enabled: true,
    domains: ["help.acme.com", "tracking.acme.com"],
    credentialRefs: ["Acme support portal"],
  },
};

export const SAMPLE_BROWSER_RUNS: Record<string, Run[]> = {
  "customer-support-agent": [
    { id: "br-1", kind: "browser", title: "Checked carrier tracking page", detail: "tracking.acme.com · 1 screenshot saved", at: ago(50), durationMs: 4200, status: "completed", retries: 0 },
    { id: "br-2", kind: "browser", title: "Opened refund form", detail: "help.acme.com · waiting for your approval before submitting", at: ago(180), durationMs: 2600, status: "waiting", retries: 0 },
    { id: "br-3", kind: "browser", title: "Looked up a delivery exception", detail: "tracking.acme.com · page did not load, retried once", at: ago(60 * 20), durationMs: 9100, status: "failed", retries: 1 },
  ],
};
