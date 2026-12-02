import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { BuildCase, Prd } from "@/lib/data";
import { KnowledgeSection, MISSING_LABEL, PrdFields } from "@/components/studio/prd-panel";
import { NEEDS_DOCUMENTS_TEXT, READY_TEXT, READY_WAITING_TEXT, readyText } from "@/components/studio/build-progress";
import { FIELD_LABEL } from "@/components/studio/project-versions";
import { buildingText } from "@/components/studio/build-text";

const KNOWLEDGE = {
  ownDocuments: true,
  companyKnowledge: ["HR policies", "Old handbook"],
  purpose: "Answer staff questions from the HR policies.",
  mustCite: true,
};
const MISSING = ["Old handbook"];

const PRD: Prd = {
  version: 2,
  name: "HR helper",
  job: "Answers staff questions about leave.",
  template: "chat",
  input: "A question",
  output: "A cited answer",
  rules: ["Cite the policy"],
  outOfScope: ["Legal advice"],
  tone: "Plain",
  examples: [{ input: "How much leave do I get?", checks: ["cites a document"] }],
  tools: ["knowledge_search"],
  knowledge: KNOWLEDGE,
  modelTier: { tier: "small", reason: "small: Fast and low-cost.", modelId: "m" },
  changed: ["knowledge"],
};

const html = (el: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(el);

describe("the plan panel's Knowledge section", () => {
  it("shows own documents, the company knowledge with missing ones marked, and the Knowledge tab link", () => {
    const out = html(createElement(KnowledgeSection, { knowledge: KNOWLEDGE, agentId: "prj_1", missing: MISSING }));
    expect(out).toContain(KNOWLEDGE.purpose);
    expect(out).toContain("Own documents</dt><dd>Yes</dd>");
    expect(out).toContain("HR policies");
    // only the missing name carries the marker
    expect(out.match(new RegExp(MISSING_LABEL, "g"))).toHaveLength(1);
    expect(out.indexOf("Old handbook")).toBeLessThan(out.indexOf(MISSING_LABEL));
    expect(out.indexOf("HR policies")).toBeLessThan(out.indexOf("Old handbook"));
    expect(out).toContain('href="/agents/prj_1/knowledge"');
    expect(out).toContain("Cites the document and page");
  });

  it("says No and None when the agent has neither", () => {
    const out = html(
      createElement(KnowledgeSection, {
        knowledge: { ...KNOWLEDGE, ownDocuments: false, companyKnowledge: [], mustCite: false },
      }),
    );
    expect(out).toContain("Own documents</dt><dd>No</dd>");
    expect(out).toContain("None");
    expect(out).not.toContain(MISSING_LABEL);
    expect(out).not.toContain("href=");
  });

  it("appears in the plan, highlighted when changed, only for knowledge agents", () => {
    const out = html(createElement(PrdFields, { prd: PRD, tier: "small", onTier: null, agentId: "prj_1" }));
    expect(out).toContain('data-testid="prd-field-knowledge" data-changed="true"');
    expect(out).toContain("Search its documents");
    const without = html(
      createElement(PrdFields, { prd: { ...PRD, knowledge: undefined, tools: [] }, tier: "small", onTier: null }),
    );
    expect(without).not.toContain("prd-field-knowledge");
    expect(FIELD_LABEL.knowledge).toBe("Knowledge");
  });
});

describe("document checks waiting for documents", () => {
  const cases: BuildCase[] = [
    { index: 0, input: "q", passed: false, flaky: false, failures: [], needs_documents: true },
    { index: 1, input: "q", passed: true, flaky: false, failures: [] },
  ];
  it("words the ready build and the waiting case", () => {
    expect(NEEDS_DOCUMENTS_TEXT).toBe("Add documents in the Knowledge tab to run this check.");
    expect(readyText({ cases })).toBe(READY_WAITING_TEXT);
    expect(readyText({ cases: [cases[1]] })).toBe(READY_TEXT);
  });
  it("never counts a waiting check as a failed test case", () => {
    const build = { status: "building" as const, stages: [], cases, error: null, round: 1, checks: ["x"] };
    expect(buildingText(build)).toContain("Some checks didn't pass");
    expect(buildingText({ ...build, checks: [] })).toContain("Some checks didn't pass");
  });
});
