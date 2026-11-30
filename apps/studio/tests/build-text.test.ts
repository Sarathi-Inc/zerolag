import { describe, expect, it } from "vitest";
import { buildingText, needsTemplateRebuild } from "@/components/studio/build-text";
import type { Build } from "@/lib/data";

const base: Build = { status: "building", stages: [], cases: [], checks: [], error: null, round: 0 };
const failingCase = { index: 0, input: "Hi", passed: false, flaky: false, failures: ["The reply doesn't mention 'days'"] };

describe("buildingText", () => {
  it("says the build keeps going on the first try", () => {
    expect(buildingText(base)).toBe("I'll show each step as it happens. You can leave — the build keeps going.");
  });
  it("blames test cases only when test cases failed", () => {
    expect(buildingText({ ...base, round: 1, cases: [failingCase] })).toBe(
      "Some test cases didn't pass, so I'm fixing them (fix 1 of 3).",
    );
  });
  it("is neutral when a package check failed", () => {
    expect(buildingText({ ...base, round: 2, checks: ["The instructions are complete: prompt.md still contains placeholder text ('TODO')"] })).toBe(
      "Some checks didn't pass, so I'm fixing them (fix 2 of 3).",
    );
  });
  it("is neutral when the cause isn't known", () => {
    expect(buildingText({ ...base, round: 3 })).toBe("Some checks didn't pass, so I'm fixing them (fix 3 of 3).");
    expect(buildingText({ ...base, round: 1, checks: undefined })).toBe("Some checks didn't pass, so I'm fixing them (fix 1 of 3).");
  });
});

describe("needsTemplateRebuild", () => {
  const ready: Build = { ...base, status: "ready" };
  it("is true when the build's template is older than the latest", () => {
    expect(needsTemplateRebuild({ ...ready, templateVersion: "1.0", latestTemplateVersion: "1.1" })).toBe(true);
  });
  it("is false when they match, or either is unknown", () => {
    expect(needsTemplateRebuild({ ...ready, templateVersion: "1.1", latestTemplateVersion: "1.1" })).toBe(false);
    expect(needsTemplateRebuild({ ...ready, templateVersion: null, latestTemplateVersion: "1.1" })).toBe(false);
    expect(needsTemplateRebuild({ ...ready, templateVersion: "1.0" })).toBe(false);
    expect(needsTemplateRebuild(null)).toBe(false);
  });
  it("is false while a build runs", () => {
    expect(needsTemplateRebuild({ ...base, templateVersion: "1.0", latestTemplateVersion: "1.1" })).toBe(false);
  });
});
