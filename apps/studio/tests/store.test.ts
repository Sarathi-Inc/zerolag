import { beforeEach, describe, expect, it, vi } from "vitest";
import { createStudioStore } from "@/lib/store";

class Mem {
  m = new Map<string, string>();
  getItem(k: string) { return this.m.get(k) ?? null; }
  setItem(k: string, v: string) { this.m.set(k, v); }
  removeItem(k: string) { this.m.delete(k); }
}

let session: Mem;
let local: Mem;
beforeEach(() => {
  session = new Mem();
  local = new Mem();
  vi.stubGlobal("window", { sessionStorage: session, localStorage: local });
});

describe("session store", () => {
  it("drafts survive re-creating the store from sessionStorage", async () => {
    const s1 = createStudioStore();
    s1.getState().saveDraft({ id: "d1", prompt: "hi" } as never);
    s1.getState().setLastTab("a1", "knowledge");
    expect(session.getItem("zl-studio")).toContain("d1");

    const s2 = createStudioStore({ skipHydration: true });
    await s2.persist.rehydrate();
    expect(s2.getState().drafts.d1).toMatchObject({ prompt: "hi" });
    expect(s2.getState().lastTabByAgent.a1).toBe("knowledge");
    expect(s2.getState().workspaceName).toBe("Aankit's workspace");
  });

  it("sidebarCollapsed goes to localStorage, not sessionStorage", async () => {
    const s1 = createStudioStore();
    s1.getState().setSidebarCollapsed(true);
    expect(session.getItem("zl-studio")).not.toContain("sidebarCollapsed");
    expect(local.getItem("zl-studio-ui")).toContain("true");
    const s2 = createStudioStore({ skipHydration: true });
    await s2.persist.rehydrate();
    expect(s2.getState().sidebarCollapsed).toBe(true);
  });
});
