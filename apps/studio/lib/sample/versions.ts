import type { Version } from "../data/types";
import { ago } from "./time";

export const SAMPLE_VERSIONS: Record<string, Version[]> = {
  "customer-support-agent": [
    { id: "v3", summary: "Added the refund policy source and a stricter escalation rule.", author: "Aankit Roy", source: "builder", createdAt: ago(125), current: true },
    { id: "v2", summary: "Connected Shopify for order status.", author: "Aankit Roy", source: "builder", createdAt: ago(60 * 24 * 2), current: false },
    { id: "v1", summary: "First version, built from your request.", author: "Aankit Roy", source: "builder", createdAt: ago(60 * 24 * 6), current: false },
  ],
};
