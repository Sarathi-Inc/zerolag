import { afterEach, describe, expect, it, vi } from "vitest";
import { isBaseType, ontologyFileProblem, ONTOLOGY_BAD_TYPE, ONTOLOGY_TOO_BIG, relationLabel } from "@/components/studio/knowledge/ontology-view";
import { notRequeuedLines, requeuedLine } from "@/components/studio/knowledge/suggestions";
import { reviewSuggestion } from "@/lib/knowledge";

afterEach(() => vi.unstubAllGlobals());

describe("ontology display", () => {
  it("renders a relationship as Type —relation→ Type", () => {
    expect(relationLabel({ source: "Person", name: "works_for", target: "Organisation" })).toBe("Person —works_for→ Organisation");
  });
  it("marks base types as shared", () => {
    expect(isBaseType("Person")).toBe(true);
    expect(isBaseType("Invoice")).toBe(false);
  });
  it("checks ontology files", () => {
    expect(ontologyFileProblem({ name: "a.YAML", size: 10 })).toBeNull();
    expect(ontologyFileProblem({ name: "a.pdf", size: 10 })).toBe(ONTOLOGY_BAD_TYPE);
    expect(ontologyFileProblem({ name: "a.owl", size: 6 * 1024 * 1024 })).toBe(ONTOLOGY_TOO_BIG);
  });
});

describe("suggestion review", () => {
  it("says how many documents are re-read and lists those that cannot be", () => {
    const requeued = [{ document_id: "d1", filename: "a.pdf", job_id: "j" }];
    expect(requeuedLine({ requeued })).toBe("Re-reading 1 document.");
    expect(requeuedLine({ requeued: [] })).toBeNull();
    expect(notRequeuedLines({ not_requeued: [{ document_id: "d2", filename: "b.pdf", reason: "Upload again." }] })).toEqual(["b.pdf: Upload again."]);
  });
  it("posts the action and a relation's ends to the API", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ suggestion: { id: "s1" } }), { status: 200, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await reviewSuggestion("s1", "accept", { source: "Person", target: "Organisation" });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/knowledge/ontology/suggestions/s1");
    expect(JSON.parse(init.body as string)).toEqual({ action: "accept", source: "Person", target: "Organisation" });
  });
});
