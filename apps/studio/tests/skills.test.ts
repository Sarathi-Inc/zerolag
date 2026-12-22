import { afterEach, describe, expect, it, vi } from "vitest";
import {
  SOURCE_LABELS,
  acceptVersion,
  agentsBehind,
  copySkill,
  deleteSkill,
  getSkill,
  groupBySource,
  importSkill,
  isBehind,
  listSkills,
  previewImport,
  saveSkill,
  setAgentSkills,
  setDelegate,
  updateAllAgents,
  uploadSkill,
  withVersion,
  type SkillDetail,
  type SkillSummary,
} from "@/lib/skills";

const s = (name: string, source: SkillSummary["source"], over: Partial<SkillSummary> = {}): SkillSummary => ({
  name,
  description: `${name} d`,
  source,
  version: 2,
  delegate_enabled: true,
  used_by: 0,
  pending_token_version: null,
  level: source === "zerolag" ? "zerolag" : "owner",
  owner_id: null,
  shared_by: null,
  ...over,
});

function mockFetch(body: unknown = {}, status = 200) {
  const fn = vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
  vi.stubGlobal("fetch", fn);
  return fn;
}
const call = (fn: ReturnType<typeof mockFetch>, i = 0) => {
  const [url, init] = fn.mock.calls[i] as unknown as [string, RequestInit];
  return { url, init };
};

afterEach(() => vi.unstubAllGlobals());

describe("labels and grouping", () => {
  it("names the three sources the way the design does", () => {
    expect(SOURCE_LABELS).toEqual({ zerolag: "From Zerolag", imported: "Imported", yours: "Yours" });
  });
  it("groups by source: yours first, then imported, then Zerolag's; empty groups left out", () => {
    const groups = groupBySource([s("b", "zerolag"), s("a", "yours"), s("c", "yours"), s("d", "imported")]);
    expect(groups.map((g) => [g.label, g.skills.map((k) => k.name)])).toEqual([
      ["Yours", ["a", "c"]],
      ["Imported", ["d"]],
      ["From Zerolag", ["b"]],
    ]);
    expect(groupBySource([s("b", "zerolag")]).map((g) => g.label)).toEqual(["From Zerolag"]);
  });
});

describe("calls", () => {
  it("lists and gets skills", async () => {
    const f = mockFetch([]);
    await listSkills();
    expect(call(f).url).toBe("/api/skills");
    await getSkill("lead-follow-up");
    expect(call(f, 1).url).toBe("/api/skills/lead-follow-up");
  });
  it("saves: PUT for an existing skill, POST for a new one", async () => {
    const f = mockFetch({ name: "x", version: 3 });
    await saveSkill("x", { description: "d", body: "b", files: { "a.md": "t" } }, false);
    expect(call(f).url).toBe("/api/skills/x");
    expect(call(f).init.method).toBe("PUT");
    expect(JSON.parse(call(f).init.body as string)).toEqual({ description: "d", body: "b", files: { "a.md": "t" } });
    await saveSkill("y", { description: "d", body: "b", files: {} }, true);
    expect(call(f, 1).url).toBe("/api/skills");
    expect(call(f, 1).init.method).toBe("POST");
    expect(JSON.parse(call(f, 1).init.body as string)).toMatchObject({ name: "y", description: "d" });
  });
  it("uploads a file as multipart", async () => {
    const f = mockFetch({ name: "x", version: 1 });
    await uploadSkill(new File(["---"], "skill.zip"));
    const { url, init } = call(f);
    expect(url).toBe("/api/skills/upload");
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.body as FormData).get("file")).toBeInstanceOf(File);
  });
  it("previews and imports a link; copies; switches Delegate; accepts; deletes", async () => {
    const f = mockFetch({});
    await previewImport("https://github.com/a/b");
    expect(call(f).url).toBe("/api/skills/import/preview");
    expect(JSON.parse(call(f).init.body as string)).toEqual({ url: "https://github.com/a/b" });
    await importSkill("https://github.com/a/b");
    expect(call(f, 1).url).toBe("/api/skills/import");
    await copySkill("starter", "my-copy");
    expect(call(f, 2).url).toBe("/api/skills/starter/copy");
    expect(JSON.parse(call(f, 2).init.body as string)).toEqual({ new_name: "my-copy" });
    await setDelegate("x", true);
    expect(call(f, 3).url).toBe("/api/skills/x/delegate");
    expect(call(f, 3).init.method).toBe("PUT");
    expect(JSON.parse(call(f, 3).init.body as string)).toEqual({ enabled: true });
    await acceptVersion("x", 4);
    expect(call(f, 4).url).toBe("/api/skills/x/accept");
    expect(JSON.parse(call(f, 4).init.body as string)).toEqual({ version: 4 });
    await deleteSkill("x");
    expect(call(f, 5).init.method).toBe("DELETE");
  });
  it("sets an agent's skills with a PUT of the list", async () => {
    const f = mockFetch({ version: 3 });
    await setAgentSkills("prj_1", [{ name: "x", version: 2 }]);
    expect(call(f).url).toBe("/api/agents/prj_1/skills");
    expect(call(f).init.method).toBe("PUT");
    expect(JSON.parse(call(f).init.body as string)).toEqual([{ name: "x", version: 2 }]);
  });
  it("throws the API's sentence", async () => {
    mockFetch({ detail: "You already have a skill with that name." }, 422);
    await expect(copySkill("a", "b")).rejects.toMatchObject({ detail: "You already have a skill with that name." });
  });
});

describe("pins", () => {
  it("a pin is behind when the library has a newer version", () => {
    expect(isBehind({ name: "x", version: 1 }, 2)).toBe(true);
    expect(isBehind({ name: "x", version: 2 }, 2)).toBe(false);
    expect(isBehind({ name: "x", version: 1 }, undefined)).toBe(false);
  });
  it("replaces one pin's version and keeps the others", () => {
    expect(withVersion([{ name: "a", version: 1 }, { name: "b", version: 1 }], "b", 3)).toEqual([
      { name: "a", version: 1 },
      { name: "b", version: 3 },
    ]);
  });
  const detail = {
    name: "x",
    version: 3,
    used_by: [
      { agent_id: "a1", title: "A", version: 1 },
      { agent_id: "a2", title: "B", version: 3 },
      { agent_id: "a3", title: "C", version: null },
    ],
  } as unknown as SkillDetail;
  it("finds the agents whose pin is behind", () => {
    expect(agentsBehind(detail).map((u) => u.agent_id)).toEqual(["a1"]);
  });
  it("updates each agent behind, keeping its other skills", async () => {
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push([url, init ?? {}]);
        const body = url === "/api/projects/a1" ? { prd: { skills: [{ name: "x", version: 1 }, { name: "y", version: 2 }] } } : { version: 2 };
        return new Response(JSON.stringify(body), { status: 200 });
      }),
    );
    const out = await updateAllAgents(detail);
    expect(out).toEqual({ updated: 1, failed: [] });
    const put = calls.find(([u]) => u === "/api/agents/a1/skills")!;
    expect(JSON.parse(put[1].body as string)).toEqual([
      { name: "x", version: 3 },
      { name: "y", version: 2 },
    ]);
  });
  it("reports the agents that could not be updated, with the sentence", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/projects/a1"
          ? new Response(JSON.stringify({ prd: { skills: [{ name: "x", version: 1 }] } }), { status: 200 })
          : new Response(JSON.stringify({ detail: "A change to this agent is waiting for approval. Approve or discard it first." }), { status: 409 }),
      ),
    );
    const out = await updateAllAgents(detail);
    expect(out.updated).toBe(0);
    expect(out.failed).toEqual([{ title: "A", message: "A change to this agent is waiting for approval. Approve or discard it first." }]);
  });
});
