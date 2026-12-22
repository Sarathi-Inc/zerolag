import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { canCopy, copiedMessage, copyAgent, MAKE_A_COPY, oneCopyAtATime, type SharedProject } from "@/lib/data";
import {
  acceptVersion,
  addSkillCoeditor,
  authorLabel,
  copySkill,
  currentLevel,
  getSkill,
  groupBySource,
  isEditable,
  isOwnSkill,
  leaveSkill,
  levelLabel,
  pendingFrom,
  pinFor,
  removeSkillCoeditor,
  saveSkill,
  setDelegate,
  setSkillShares,
  sharedByLine,
  skillHref,
  type SkillDetail,
  type SkillSummary,
} from "@/lib/skills";
import { rowAside } from "@/components/studio/skills/skill-list";
import { editNote, readOnlyNote } from "@/components/studio/skills/skill-view";

vi.mock("next/navigation", async (original) => ({ ...(await original<object>()), useRouter: () => ({ push: vi.fn() }) }));

function stubFetch(body: unknown = {}, status = 200) {
  const f = vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
  vi.stubGlobal("fetch", f);
  return f;
}
const call = (f: ReturnType<typeof stubFetch>, i = 0) => {
  const [url, init] = f.mock.calls[i] as unknown as [string, RequestInit];
  return { url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(init.body as string) : undefined };
};
afterEach(() => vi.unstubAllGlobals());

describe("Make a copy", () => {
  it("says what was copied, in the exact words", () => {
    expect(MAKE_A_COPY).toBe("Make a copy");
    expect(copiedMessage([])).toBe("Copied.");
    expect(copiedMessage(["its own documents"])).toBe("Copied. Not copied: its own documents.");
    expect(copiedMessage(["its own documents", "the owner's knowledge", "2 skills not shared with you", "team members"])).toBe(
      "Copied. Not copied: its own documents, the owner's knowledge, 2 skills not shared with you, team members.",
    );
  });

  it("posts to the agent's copy route", async () => {
    const f = stubFetch({ id: "prj_new", notCopied: [] });
    expect(await copyAgent("prj_1")).toEqual({ id: "prj_new", notCopied: [] });
    expect(call(f)).toMatchObject({ url: "/api/agents/prj_1/copy", method: "POST" });
  });

  it("makes one copy on a double click, then opens it with the sentence", async () => {
    let finish: (v: { id: string; notCopied: string[] }) => void = () => {};
    const copy = vi.fn(() => new Promise<{ id: string; notCopied: string[] }>((r) => (finish = r)));
    const done = vi.fn();
    const go = oneCopyAtATime(copy, done, vi.fn());
    const first = go("prj_1");
    void go("prj_1"); // the second click while the first is on its way
    finish({ id: "prj_new", notCopied: ["team members"] });
    await first;
    await go("prj_1"); // and after it was made, while the page moves to the copy
    expect(copy).toHaveBeenCalledTimes(1);
    expect(done).toHaveBeenCalledWith("prj_new", "Copied. Not copied: team members.");
  });

  it("may be tried again after a failure", async () => {
    const copy = vi.fn().mockRejectedValueOnce(new Error("x")).mockResolvedValueOnce({ id: "prj_new", notCopied: [] });
    const done = vi.fn();
    const failed = vi.fn();
    const go = oneCopyAtATime(copy, done, failed);
    await go("prj_1");
    await go("prj_1");
    expect(failed).toHaveBeenCalledTimes(1);
    expect(done).toHaveBeenCalledWith("prj_new", "Copied.");
  });

  it("is offered to the owner, a co-editor and a use share, never an outside collaborator", () => {
    expect(canCopy("owner")).toBe(true);
    expect(canCopy("editor")).toBe(true);
    expect(canCopy("use")).toBe(true);
    expect(canCopy("collaborator")).toBe(false);
  });

  it("sits on the Shared with me row of a use or edit share, and the shared agent's Try page", async () => {
    const { SharedRosterRow } = await import("@/components/studio/agent-row");
    const { SharedAgentTry } = await import("@/components/studio/shared-agent-try");
    const { TooltipProvider } = await import("@/components/ui/tooltip");
    const row = (o: Partial<SharedProject>) =>
      ({ id: "prj_1", title: "Refund helper", status: "ready", ownerEmail: "priya@x.io", isEmployee: false, ...o }) as SharedProject;
    const html = (p: SharedProject) => renderToStaticMarkup(createElement(SharedRosterRow, { project: p }));
    expect(html(row({ access: "use" }))).toContain(MAKE_A_COPY);
    expect(html(row({ access: "edit" }))).toContain(MAKE_A_COPY);
    expect(html(row({ access: "collaborator" }))).not.toContain(MAKE_A_COPY);
    // the button is beside the row's link, not inside it
    expect(html(row({ access: "use" }))).toMatch(/<\/a><div[^>]*><button/);
    const tried = renderToStaticMarkup(
      createElement(TooltipProvider, null, createElement(SharedAgentTry, { project: row({ access: "use", tryPage: null }) })),
    );
    expect(tried).toContain(MAKE_A_COPY);
  });
});

const sk = (name: string, over: Partial<SkillSummary> = {}): SkillSummary => ({
  name,
  description: `${name} d`,
  source: "yours",
  version: 1,
  delegate_enabled: true,
  used_by: 0,
  pending_token_version: null,
  level: "owner",
  owner_id: null,
  shared_by: null,
  ...over,
});
const shared = (name: string, level: "use" | "edit", over: Partial<SkillSummary> = {}) =>
  sk(name, { level, owner_id: "usr_priya", shared_by: "priya@x.io", ...over });

describe("shared skills in the library", () => {
  it("groups colleagues' skills under Shared with you, beside the person's own of the same name", () => {
    const groups = groupBySource([sk("b", { source: "zerolag", level: "zerolag" }), sk("a"), shared("a", "use"), shared("c", "edit", { source: "imported" })]);
    expect(groups.map((g) => [g.label, g.skills.map((s) => `${s.name}:${s.level}`)])).toEqual([
      ["Yours", ["a:owner"]],
      ["Shared with you", ["a:use", "c:edit"]],
      ["From Zerolag", ["b:zerolag"]],
    ]);
  });

  it("says who shared it and how", () => {
    expect(sharedByLine(shared("a", "use"))).toBe("Shared by priya@x.io");
    expect(sharedByLine(sk("a"))).toBeNull();
    expect(levelLabel("use")).toBe("Can use");
    expect(levelLabel("edit")).toBe("Can edit");
    expect(rowAside(shared("a", "edit"))).toBe("Shared by priya@x.io · Can edit");
    expect(rowAside(sk("a", { used_by: 2 }))).toBe("Used by 2 agents");
  });

  it("opens a colleague's skill by its owner, and pins it with them", () => {
    expect(skillHref(shared("a b", "use"))).toBe("/skills/a%20b?owner=usr_priya");
    expect(skillHref(sk("a"))).toBe("/skills/a");
    expect(pinFor(shared("a", "use"))).toEqual({ name: "a", version: 1, ownerId: "usr_priya" });
    expect(pinFor(sk("a"))).toEqual({ name: "a", version: 1 });
  });

  it("edits only at edit level; deleting and sharing stay the owner's", () => {
    expect([isEditable(sk("a")), isOwnSkill(sk("a"))]).toEqual([true, true]);
    expect([isEditable(shared("a", "edit")), isOwnSkill(shared("a", "edit"))]).toEqual([true, false]);
    expect([isEditable(shared("a", "use")), isOwnSkill(shared("a", "use"))]).toEqual([false, false]);
    expect(isEditable(sk("z", { source: "zerolag", level: "zerolag" }))).toBe(false);
    expect(readOnlyNote("use")).toBe(
      "This skill is shared with you to use. Only its owner or an editor can change it. Copy it to make your own.",
    );
    expect(readOnlyNote("zerolag")).toBe("Zerolag's own skills can't be changed. Copy one to make it yours.");
    expect(editNote("priya@x.io")).toBe(
      "Your changes are saved as a new version of priya@x.io's skill. Their Delegate keeps its version until they accept yours.",
    );
  });

  it("names the colleague's skill on every call about it", async () => {
    const f = stubFetch({});
    await getSkill("a", "usr_priya");
    await saveSkill("a", { description: "d", body: "b", files: {} }, false, "usr_priya");
    await copySkill("a", "mine", "usr_priya");
    await setDelegate("a", true, "usr_priya");
    await acceptVersion("a", 2, "usr_priya");
    await leaveSkill("a", "usr_priya");
    expect(f.mock.calls.map((_, i) => `${call(f, i).method} ${call(f, i).url}`)).toEqual([
      "GET /api/skills/a?owner=usr_priya",
      "PUT /api/skills/a?owner=usr_priya",
      "POST /api/skills/a/copy?owner=usr_priya",
      "PUT /api/skills/a/delegate?owner=usr_priya",
      "POST /api/skills/a/accept?owner=usr_priya",
      "DELETE /api/skills/a/coeditors/me?owner=usr_priya",
    ]);
    await getSkill("a");
    expect(call(f, 6).url).toBe("/api/skills/a");
  });

  it("shares with an audience at a level, and adds and removes co-editors", async () => {
    const f = stubFetch({ audiences: [], shares: [], coeditors: [] });
    await setSkillShares("a", "organisation", "edit");
    await setSkillShares("a", "dep:dep_1", "use");
    await setSkillShares("a", "only_me", "use");
    await addSkillCoeditor("a", "rahul@x.io");
    await removeSkillCoeditor("a", "shr_1");
    expect(call(f, 0)).toMatchObject({ url: "/api/skills/a/shares", method: "PUT", body: { audience: "organisation", level: "edit" } });
    expect(call(f, 1).body).toEqual({ audience: { department_id: "dep_1" }, level: "use" });
    expect(call(f, 2).body).toEqual({ audience: "only_me", level: "use" });
    expect(call(f, 3)).toMatchObject({ url: "/api/skills/a/coeditors", method: "POST", body: { email: "rahul@x.io" } });
    expect(call(f, 4)).toMatchObject({ url: "/api/skills/a/coeditors/shr_1", method: "DELETE" });
    expect(currentLevel({ shares: [] })).toBe("use");
    expect(currentLevel({ shares: [{ id: "s", audience_kind: "organisation", audience_id: "o", name: "Acme", level: "edit" }] })).toBe("edit");
  });

  it("shows the owner a co-editor's waiting version by who wrote it", () => {
    const detail = (versions: SkillDetail["versions"], over: Partial<SkillDetail> = {}) =>
      ({ pending_token_version: 2, versions, shared_by: null, ...over }) as SkillDetail;
    const v2 = { version: 2, author: "owner" as const, editor: "rahul@x.io", token_name: null, created_at: null };
    const v1 = { version: 1, author: "owner" as const, editor: null, token_name: null, created_at: null };
    expect(pendingFrom(detail([v2, v1]))).toBe("rahul@x.io");
    expect(authorLabel(v2)).toBe("rahul@x.io");
    expect(authorLabel(v1)).toBe("You");
    // a colleague's skill: their own versions are theirs, not "You"
    expect(authorLabel(v1, "priya@x.io")).toBe("priya@x.io");
    expect(pendingFrom(detail([{ ...v2, editor: null }, v1], { shared_by: "priya@x.io" }))).toBe("priya@x.io");
    expect(pendingFrom(detail([{ ...v2, author: "token", editor: null, token_name: "Laptop" }, v1]))).toBe("Laptop");
  });
});
