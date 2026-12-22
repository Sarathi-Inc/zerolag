import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { KbDetail } from "@/components/studio/knowledge/kb-detail";
import { collectionAudienceOptions } from "@/components/studio/knowledge/collection-share";
import {
  addEditor,
  createBase,
  getCollectionShares,
  getEditors,
  removeEditor,
  setCollectionShare,
  type KnowledgeBase,
} from "@/lib/knowledge";
import {
  adminOnlyNote,
  canShare,
  levelLabel,
  READ_ONLY_NOTE,
  readerAudience,
  readerOptions,
  sectionOf,
  sections,
} from "@/components/studio/knowledge/collections";
import type { Organisation } from "@/lib/organisation";

const kb = (o: Partial<KnowledgeBase>): KnowledgeBase => ({
  id: "kb",
  name: "Policies",
  level: "company",
  graph_enabled: false,
  document_count: 0,
  indexed_count: 0,
  queued_count: 0,
  updated_at: null,
  connected_agents: 0,
  read_by: [],
  group: "personal",
  department: null,
  access: "manage",
  can_read: true,
  owner_email: null,
  ...o,
});

describe("sections on the Knowledge page", () => {
  it("puts each collection in its group", () => {
    expect(sectionOf(kb({}))).toBe("Yours");
    expect(sectionOf(kb({ group: "company", access: "use" }))).toBe("Company");
    expect(sectionOf(kb({ group: "department", department: { id: "d1", name: "Sales" } }))).toBe("Sales");
    expect(sectionOf(kb({ access: "use", owner_email: "sam@acme.test" }))).toBe("Shared with you");
    // a colleague's personal collection you edit is shared with you too
    expect(sectionOf(kb({ access: "edit", owner_email: "sam@acme.test" }))).toBe("Shared with you");
  });

  it("orders Yours, Company, departments by name, then Shared with you", () => {
    const list = [
      kb({ id: "s", name: "S", access: "use", owner_email: "sam@acme.test" }),
      kb({ id: "z", name: "Z", group: "department", department: { id: "d2", name: "Support" } }),
      kb({ id: "c", name: "C", group: "company" }),
      kb({ id: "b", name: "B", group: "department", department: { id: "d1", name: "Sales" } }),
      kb({ id: "y2", name: "Y2" }),
      kb({ id: "y1", name: "Y1" }),
      kb({ id: "a", name: "A", group: "department", department: { id: "d1", name: "Sales" } }),
    ];
    expect(sections(list).map((s) => [s.title, s.bases.map((b) => b.id)])).toEqual([
      ["Yours", ["y1", "y2"]],
      ["Company", ["c"]],
      ["Sales", ["a", "b"]],
      ["Support", ["z"]],
      ["Shared with you", ["s"]],
    ]);
  });

  it("keeps departments with one name apart", () => {
    const list = [
      kb({ id: "x", name: "X", group: "department", department: { id: "d9", name: "Company" } }),
      kb({ id: "c", name: "C", group: "company" }),
    ];
    expect(sections(list).map((s) => [s.title, s.bases.map((b) => b.id)])).toEqual([
      ["Company", ["c"]],
      ["Company", ["x"]],
    ]);
  });

  it("has the fixed notes", () => {
    expect(READ_ONLY_NOTE).toBe("You can read and search this collection. Its editors change it.");
    expect(adminOnlyNote("Sales")).toBe("You manage this collection but aren't in Sales, so its documents stay hidden.");
  });

  it("offers sharing only on personal collections the person owns", () => {
    expect(canShare(kb({}))).toBe(true);
    expect(canShare(kb({ access: "edit", owner_email: "sam@acme.test" }))).toBe(false);
    expect(canShare(kb({ group: "company" }))).toBe(false);
    expect(canShare(kb({ group: "department", department: { id: "d1", name: "Sales" } }))).toBe(false);
  });

  it("labels each checklist entry with its level", () => {
    expect(levelLabel({ group: "personal" })).toBe("Personal");
    expect(levelLabel({ group: "company" })).toBe("Company");
    expect(levelLabel({ group: "department", department: { id: "d1", name: "Sales" } })).toBe("Sales");
    expect(levelLabel({})).toBeNull();
  });
});

const org = (): Organisation => ({
  id: "org_1",
  name: "Acme",
  role: "member",
  members: [],
  invites: [],
  departments: [
    { id: "every", name: "Everyone", is_default: true, member_ids: ["u1", "u2"] },
    { id: "d2", name: "Support", is_default: false, member_ids: ["u1"] },
    { id: "d1", name: "Sales", is_default: false, member_ids: ["u1", "u2"] },
    { id: "d3", name: "Legal", is_default: false, member_ids: ["u2"] },
  ],
});

describe("Who can read it", () => {
  it("offers Only you, each department the person is in, and everyone", () => {
    expect(readerOptions(org(), "u1").map((o) => o.label)).toEqual(["Only you", "Sales", "Support", "Everyone at Acme"]);
    expect(readerOptions(org(), "u2").map((o) => o.label)).toEqual(["Only you", "Legal", "Sales", "Everyone at Acme"]);
  });

  it("offers only Only you without an organisation", () => {
    expect(readerOptions(null, "u1").map((o) => o.label)).toEqual(["Only you"]);
  });

  it("turns a choice into the create body's audience", () => {
    expect(readerAudience("personal")).toEqual({ kind: "personal" });
    expect(readerAudience("organisation")).toEqual({ kind: "organisation" });
    expect(readerAudience("dep:d1")).toEqual({ kind: "department", id: "d1" });
  });
});

type Reply = { status: number; body?: unknown };
function stubFetch(replies: Reply[]) {
  const f = vi.fn(async () => {
    const r = replies.shift() ?? { status: 200, body: {} };
    return new Response(r.status === 204 ? null : JSON.stringify(r.body ?? {}), { status: r.status });
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const call = (f: ReturnType<typeof stubFetch>, n = 0) => f.mock.calls[n] as unknown as [string, RequestInit];
afterEach(() => vi.unstubAllGlobals());

describe("collection routes", () => {
  it("creates with an audience", async () => {
    const f = stubFetch([{ status: 201, body: kb({ group: "company" }) }]);
    await createBase("Policies", { kind: "organisation" });
    expect(call(f)[1].body).toBe('{"name":"Policies","audience":{"kind":"organisation"}}');
  });

  it("calls the editor and share routes", async () => {
    let f = stubFetch([{ status: 200, body: { editors: [] } }]);
    await getEditors("kb_1");
    expect(call(f)[0]).toBe("/api/knowledge/bases/kb_1/editors");
    f = stubFetch([{ status: 200, body: { editors: [] } }]);
    await addEditor("kb_1", "sam@acme.test");
    expect(call(f)[1].method).toBe("PUT");
    expect(call(f)[1].body).toBe('{"email":"sam@acme.test"}');
    f = stubFetch([{ status: 204 }]);
    await removeEditor("kb_1", "u_2");
    expect(call(f)[0]).toBe("/api/knowledge/bases/kb_1/editors/u_2");
    expect(call(f)[1].method).toBe("DELETE");
    f = stubFetch([{ status: 200, body: { audiences: [], shares: [] } }]);
    await getCollectionShares("kb_1");
    expect(call(f)[0]).toBe("/api/knowledge/bases/kb_1/shares");
    f = stubFetch([{ status: 200, body: { audiences: [], shares: [] } }]);
    await setCollectionShare("kb_1", "dep:d1");
    expect(call(f)[1].method).toBe("PUT");
    expect(call(f)[1].body).toBe('{"audience":{"department_id":"d1"}}');
  });
});

describe("collection page by access", () => {
  const page = (o: Partial<KnowledgeBase>) =>
    renderToStaticMarkup(
      createElement(KbDetail, { kb: kb(o), onKbChange: () => {}, onDocuments: () => {}, onRename: () => {}, onDelete: () => {} }),
    );
  const html = (t: string) => t.replace(/'/g, "&#x27;");

  it("lets a manager change everything", () => {
    const h = page({});
    expect(h).toContain("Rename");
    expect(h).toContain("Add documents");
    expect(h).toContain("Connect facts across documents");
    expect(h).toContain("Editors");
    expect(h).toContain("Who can read it");
    expect(h).not.toContain(READ_ONLY_NOTE);
  });

  it("shows a reader the note and no changes", () => {
    const h = page({ group: "company", access: "use" });
    expect(h).toContain(READ_ONLY_NOTE);
    expect(h).not.toContain("Rename");
    expect(h).not.toContain("Add documents");
    expect(h).not.toContain("Connect facts across documents");
    expect(h).not.toContain(`More for Policies`);
    expect(h).not.toContain("Editors");
    expect(h).toContain("Try a search");
  });

  it("lets an editor of a colleague's collection change documents but not share or delete", () => {
    const h = page({ access: "edit", owner_email: "sam@acme.test" });
    expect(h).toContain("Shared by sam@acme.test");
    expect(h).toContain("Add documents");
    expect(h).not.toContain("More for Policies");
    expect(h).not.toContain("Who can read it");
  });

  it("shows an admin outside the department no documents", () => {
    const h = page({ group: "department", department: { id: "d1", name: "Sales" }, can_read: false });
    expect(h).toContain(html(adminOnlyNote("Sales")));
    expect(h).toContain("Editors");
    expect(h).toContain("More for Policies");
    expect(h).not.toContain("Rename");
    expect(h).not.toContain("Try a search");
    expect(h).not.toContain("Add documents");
  });
});

describe("Collection share panel", () => {
  it("offers Everyone at <organisation>, as the create dialog does", () => {
    const audiences = [
      { kind: "organisation" as const, id: "org_1", name: "Acme" },
      { kind: "department" as const, id: "dep_1", name: "Sales" },
    ];
    expect(collectionAudienceOptions({ audiences }).map((o) => o.label)).toEqual(["Only you", "Everyone at Acme", "Sales"]);
  });
});
