import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Prd } from "@/lib/data";
import { PrdFields } from "@/components/studio/prd-panel";
import { FIELD_LABEL } from "@/components/studio/project-versions";

const PRD: Prd = {
  version: 2,
  name: "Helper",
  job: "Helps.",
  template: "chat",
  input: "A question",
  output: "An answer",
  rules: ["Be brief"],
  outOfScope: ["Legal"],
  tone: "Plain",
  examples: [{ input: "Hi", checks: ["greets"] }],
  tools: [],
  memory: { remember: ["Preferred name", "Home city"], retentionDays: 30 },
  modelTier: { tier: "small", reason: "small: Fast.", modelId: "m" },
  changed: ["memory"],
};

const render = (prd: Prd) => renderToStaticMarkup(createElement(PrdFields, { prd, tier: "small", onTier: null }));

describe("the plan panel's Memory field", () => {
  it("lists the kinds and the retention", () => {
    const out = render(PRD);
    expect(out).toContain("Memory");
    expect(out).toContain("Preferred name");
    expect(out).toContain("Home city");
    expect(out).toContain("Kept for 30 days");
  });
  it("says kept until deleted without a limit, and one day in the singular", () => {
    expect(render({ ...PRD, memory: { remember: ["A"], retentionDays: null } })).toContain("Kept until deleted");
    expect(render({ ...PRD, memory: { remember: ["A"], retentionDays: 1 } })).toContain("Kept for 1 day");
  });
  it("is absent without memory and labelled in the version history", () => {
    expect(render({ ...PRD, memory: undefined, changed: [] })).not.toContain("Kept ");
    expect(FIELD_LABEL.memory).toBe("Memory");
  });
});
