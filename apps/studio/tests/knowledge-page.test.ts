import { afterEach, describe, expect, it, vi } from "vitest";
import { BAD_TYPE, TOO_BIG, searchBase, validateFiles } from "@/lib/knowledge";
import {
  chipFor,
  deleteConfirm,
  hasActive,
  LOW_QUALITY,
  passageDate,
  passageSource,
  REFUSED,
} from "@/components/studio/knowledge/doc-status";

const file = (name: string, size = 10) => ({ name, size }) as File;

describe("per-file upload validation", () => {
  it("keeps valid files and gives each invalid one its own sentence", () => {
    const { valid, invalid } = validateFiles([file("a.pdf"), file("b.exe"), file("c.txt", 60 * 1024 * 1024)]);
    expect(valid.map((f) => f.name)).toEqual(["a.pdf"]);
    expect(invalid.map((p) => [p.file.name, p.message])).toEqual([
      ["b.exe", BAD_TYPE],
      ["c.txt", TOO_BIG],
    ]);
  });
});

describe("status chip", () => {
  it("maps statuses to words", () => {
    expect(chipFor({ status: "queued" }).label).toBe("Queued");
    expect(chipFor({ status: "running" }).label).toBe("Reading");
    expect(chipFor({ status: "ready" }).label).toBe("Ready");
    expect(chipFor({ status: "failed" }).label).toBe("Failed");
  });
  it("polls only while something is queued or running", () => {
    expect(hasActive([{ status: "ready" }, { status: "failed" }])).toBe(false);
    expect(hasActive([{ status: "ready" }, { status: "running" }])).toBe(true);
    expect(hasActive([{ status: "queued" }])).toBe(true);
  });
  it("has the fixed sentences", () => {
    expect(LOW_QUALITY).toBe("Some pages had little readable text.");
    expect(REFUSED).toBe("That isn't in the knowledge I have.");
  });
});

describe("delete confirm", () => {
  it("says a failed row goes alone", () => {
    const t = deleteConfirm({ status: "failed", filename: "a.pdf", title: "a.pdf" });
    expect(t).toContain("only the failed upload of a.pdf");
    expect(t).toContain("stays");
  });
  it("says a good row takes its older versions", () => {
    expect(deleteConfirm({ status: "ready", filename: "a.pdf", title: "Plans" })).toContain("earlier versions");
  });
});

describe("passages", () => {
  it("names the document with page or unit, and formats the date", () => {
    expect(passageSource({ document: "Plans", page: 3 })).toBe("Plans · page 3");
    expect(passageSource({ document: "Sheet", unit: "Sheet1" })).toBe("Sheet · Sheet1");
    expect(passageDate({ effective_date: "2026-03-03" })).toBe("3 Mar 2026");
    expect(passageDate({ effective_date: null })).toBeNull();
  });
});

describe("searchBase", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("posts the question to the base", async () => {
    const f = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ passages: [], refused: true, scope_version: 1 }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", f);
    const r = await searchBase("kb_1", "hi");
    expect(r.refused).toBe(true);
    expect(f.mock.calls[0][0]).toBe("/api/knowledge/bases/kb_1/search");
  });
});

describe("the Knowledge page's collections", () => {
  it("names who reads a collection, or warns that nothing does", async () => {
    const { readersLine, NO_READER } = await import("@/components/studio/knowledge/collections");
    expect(readersLine({ read_by: [] })).toBe(NO_READER);
    expect(NO_READER).toBe("No agent reads it yet");
    expect(
      readersLine({
        read_by: [
          { agent_id: "a1", name: "First" },
          { agent_id: "a2", name: "Second" },
        ],
      }),
    ).toBe("Read by First, Second");
  });

  it("selects the collection in the address, else the first", async () => {
    const { selectedBase } = await import("@/components/studio/knowledge/collections");
    const bases = [{ id: "kb_1" }, { id: "kb_2" }];
    expect(selectedBase(bases, "kb_2")).toBe("kb_2");
    expect(selectedBase(bases, "kb_gone")).toBe("kb_1");
    expect(selectedBase(bases, null)).toBe("kb_1");
    expect(selectedBase([], "kb_1")).toBeNull();
  });

  it("counts documents and those still being read, leaving waiting uploads out", async () => {
    const { collectionMeta, documentCount } = await import("@/components/studio/knowledge/collections");
    const docs = [
      { status: "ready" as const },
      { status: "running" as const },
      { status: "queued" as const, job: true },
    ];
    expect(documentCount(docs)).toBe(2);
    expect(collectionMeta(docs)).toBe("2 documents, 2 still being read");
    expect(collectionMeta([{ status: "ready" as const }])).toBe("1 document");
  });

  it("sums up company terms: the company's own first, a few chips, open suggestions", async () => {
    const { termsSummary } = await import("@/components/studio/knowledge/collections");
    const type = (name: string) => ({ name, description: "", aliases: [], attributes: [], examples: [] });
    const state = {
      ontology: {
        version: "v2",
        parent: null,
        entity_types: ["Person", "Document", "Alpha", "Beta"].map(type),
        relation_types: [],
      },
    };
    const s = termsSummary(state, [{ status: "open" }, { status: "accepted" }, { status: "open" }], 3);
    expect(s.count).toBe(4);
    expect(s.chips).toEqual(["Alpha", "Beta", "Person"]);
    expect(s.more).toBe(1);
    expect(s.suggestions).toBe(2);
  });
});
