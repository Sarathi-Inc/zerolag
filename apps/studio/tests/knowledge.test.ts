import { afterEach, describe, expect, it, vi } from "vitest";
import {
  BAD_TYPE,
  TOO_BIG,
  TOO_MANY_DOCS,
  TOO_MANY_FILES,
  createBase,
  deleteBase,
  listBases,
  reviewSuggestion,
  searchAgent,
  setConnection,
  setDocumentSwitch,
  updateBase,
  validateFiles,
  activateOntology,
  draftOntology,
  getOntology,
  listSuggestions,
  agentKnowledge,
  deleteDocument,
  listDocuments,
} from "@/lib/knowledge";

function stubFetch(body: unknown = {}, status = 200) {
  const fn = vi.fn(async () => new Response(status === 204 ? null : JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fn);
  return fn;
}
function call(fn: ReturnType<typeof stubFetch>) {
  const [path, init] = fn.mock.calls[0] as unknown as [string, RequestInit];
  return { path, method: init.method, body: init.body };
}

afterEach(() => vi.unstubAllGlobals());

describe("knowledge client", () => {
  it("builds paths, methods and bodies", async () => {
    const cases: [() => Promise<unknown>, string, string, string | undefined][] = [
      [() => listBases(), "/api/knowledge/bases", "GET", undefined],
      [() => createBase("Policies"), "/api/knowledge/bases", "POST", '{"name":"Policies"}'],
      [() => updateBase("kb_1", { name: "New" }), "/api/knowledge/bases/kb_1", "PATCH", '{"name":"New"}'],
      [() => updateBase("kb_1", { graph_enabled: true }), "/api/knowledge/bases/kb_1", "PATCH", '{"graph_enabled":true}'],
      [() => listDocuments("kb_1"), "/api/knowledge/bases/kb_1/documents", "GET", undefined],
      [() => deleteDocument("doc_1"), "/api/knowledge/documents/doc_1", "DELETE", "{}"],
      [() => agentKnowledge("a1"), "/api/knowledge/agents/a1", "GET", undefined],
      [() => setConnection("a1", "kb_1", true), "/api/knowledge/agents/a1/connections/kb_1", "PUT", '{"enabled":true}'],
      [() => setDocumentSwitch("a1", "d1", false), "/api/knowledge/agents/a1/documents/d1", "PUT", '{"enabled":false}'],
      [() => searchAgent("a1", "refund"), "/api/knowledge/agents/a1/search", "POST", '{"query":"refund"}'],
      [() => getOntology(), "/api/knowledge/ontology", "GET", undefined],
      [() => draftOntology("kb_1"), "/api/knowledge/ontology/draft", "POST", '{"kb_id":"kb_1"}'],
      [() => activateOntology("v2"), "/api/knowledge/ontology/activate", "POST", '{"version":"v2"}'],
      [() => listSuggestions(), "/api/knowledge/ontology/suggestions", "GET", undefined],
      [() => reviewSuggestion("s1", "reject"), "/api/knowledge/ontology/suggestions/s1", "POST", '{"action":"reject"}'],
      [
        () => reviewSuggestion("s1", "accept", { source: "A", target: "B" }),
        "/api/knowledge/ontology/suggestions/s1",
        "POST",
        '{"action":"accept","source":"A","target":"B"}',
      ],
    ];
    for (const [run, path, method, body] of cases) {
      const fn = stubFetch([]);
      await run();
      expect(call(fn)).toEqual({ path, method, body });
    }
  });

  it("deleting a base resolves on 204", async () => {
    stubFetch(null, 204);
    await expect(deleteBase("kb_1")).resolves.toBeUndefined();
  });
});

describe("validateFiles", () => {
  const file = (name: string, size = 10) => {
    const f = new File(["x"], name);
    Object.defineProperty(f, "size", { value: size });
    return f;
  };

  it("accepts allowed types and refuses others with the server's sentence", () => {
    const { valid, invalid } = validateFiles([file("a.PDF"), file("b.exe"), file("noext")]);
    expect(valid.map((f) => f.name)).toEqual(["a.PDF"]);
    expect(invalid.map((i) => i.message)).toEqual([BAD_TYPE, BAD_TYPE]);
    expect(BAD_TYPE).toBe("Zerolag can't read this file type yet.");
  });

  it("refuses files over 50 MB", () => {
    const { valid, invalid } = validateFiles([file("big.pdf", 50 * 1024 * 1024 + 1), file("ok.pdf", 50 * 1024 * 1024)]);
    expect(valid).toHaveLength(1);
    expect(invalid[0].message).toBe(TOO_BIG);
    expect(TOO_BIG).toBe("This file is larger than 50 MB.");
  });

  it("allows at most 20 files per upload", () => {
    const files = Array.from({ length: 22 }, (_, i) => file(`f${i}.txt`));
    const { valid, invalid } = validateFiles(files);
    expect(valid).toHaveLength(20);
    expect(invalid.map((i) => i.message)).toEqual([TOO_MANY_FILES, TOO_MANY_FILES]);
  });

  it("stops at 200 documents but lets a same-name file replace one", () => {
    const { valid, invalid } = validateFiles([file("new.txt"), file("old.txt")], 200, ["old.txt"]);
    expect(valid.map((f) => f.name)).toEqual(["old.txt"]);
    expect(invalid[0].message).toBe(TOO_MANY_DOCS);
    expect(TOO_MANY_DOCS).toBe("This collection already has 200 documents.");
  });
});

describe("deleteWarning", () => {
  it("names how many agents are connected", async () => {
    const { deleteWarning } = await import("@/components/studio/knowledge/kb-list");
    expect(deleteWarning({ name: "Policies", connected_agents: 0 })).toContain("No agents are using it.");
    expect(deleteWarning({ name: "Policies", connected_agents: 1 })).toContain("1 agent uses it");
    expect(deleteWarning({ name: "Policies", connected_agents: 3 })).toContain("3 agents use it");
  });
  it("names the agents that read it", async () => {
    const { deleteWarning } = await import("@/components/studio/knowledge/kb-list");
    const r = (name: string) => ({ agent_id: `prj_${name}`, name });
    expect(deleteWarning({ name: "Policies", connected_agents: 1, read_by: [r("First")] })).toContain(
      "First reads it and will stop finding these documents.",
    );
    expect(deleteWarning({ name: "Policies", connected_agents: 3, read_by: [r("A"), r("B"), r("C")] })).toContain(
      "A, B and C read it",
    );
    expect(deleteWarning({ name: "Policies", connected_agents: 0, read_by: [] })).toContain("No agents are using it.");
  });
});

describe("createBase", () => {
  it("fills in the counts the create route does not return", async () => {
    stubFetch({ id: "kb_1", name: "Policies", level: "company", graph_enabled: false, document_count: 0 }, 201);
    const kb = await createBase("Policies");
    expect(kb).toMatchObject({ indexed_count: 0, queued_count: 0, updated_at: null, connected_agents: 0, name: "Policies" });
  });
});
