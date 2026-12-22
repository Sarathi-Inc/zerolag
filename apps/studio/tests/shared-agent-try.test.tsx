import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  AGENT_LEVEL_LINE,
  knowledgeLine,
  levelLine,
  LEVEL_LINE,
  loadSharedAgent,
  SHARED_TRY_BANNER,
  shareDescription,
  type ProjectAgent,
  type SharedProject,
} from "@/lib/data";
import { SharedAgentTry } from "@/components/studio/shared-agent-try";
import { canShareForUse } from "@/components/studio/agent-header";
import { TooltipProvider } from "@/components/ui/tooltip";

// the page's Make a copy button moves to the copy once made
vi.mock("next/navigation", async (original) => ({ ...(await original<object>()), useRouter: () => ({ push: vi.fn() }) }));

function stubFetch(body: unknown, status = 200) {
  const f = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
}
afterEach(() => vi.unstubAllGlobals());

const row = (o: Partial<SharedProject> = {}): SharedProject =>
  ({
    id: "prj_1",
    title: "Refund helper",
    status: "ready",
    ownerEmail: "priya@x.io",
    isEmployee: false,
    access: "use",
    tryPage: { template: "chat", hasMemory: false },
    ...o,
  }) as SharedProject;

const render = (project: SharedProject) =>
  renderToStaticMarkup(createElement(TooltipProvider, null, createElement(SharedAgentTry, { project })));

describe("a chat or io agent shared for use", () => {
  it("is found among the shared rows only when shared for use and not an AI employee", async () => {
    stubFetch([row(), row({ id: "prj_2", isEmployee: true }), row({ id: "prj_3", access: "edit" })]);
    expect((await loadSharedAgent("prj_1"))?.id).toBe("prj_1");
    expect(await loadSharedAgent("prj_2")).toBeNull();
    expect(await loadSharedAgent("prj_3")).toBeNull();
    expect(await loadSharedAgent("prj_9")).toBeNull();
  });

  it("shows its Try page only, with the banner and who shared it", () => {
    const html = render(row());
    expect(SHARED_TRY_BANNER).toBe("Your own test session. It runs on your account.");
    expect(html).toContain(SHARED_TRY_BANNER);
    expect(html).toContain("Shared by priya@x.io");
    expect(html).toContain("Try Refund helper");
    // no tabs, no test cases, no build link: those are the owner's
    expect(html).not.toContain("Test cases");
    expect(html).not.toContain("View build");
    expect(html).not.toContain('role="tablist"');
  });

  it("says so when it can't be tried yet", () => {
    const html = render(row({ tryPage: null }));
    expect(html).toContain("This agent isn&#x27;t ready to try yet.");
    expect(html).not.toContain(SHARED_TRY_BANNER);
  });
});

describe("sharing a chat or io agent for use", () => {
  const project = (template: string, status = "ready", build = "ready") =>
    ({ draft: { id: "prj_1", status, prd: { template } }, build: { status: build } }) as unknown as ProjectAgent;

  it("is offered once a chat or io agent is built, never for a task agent", () => {
    expect(canShareForUse(project("chat"))).toBe(true);
    expect(canShareForUse(project("io"))).toBe(true);
    expect(canShareForUse(project("task"))).toBe(false);
    expect(canShareForUse(project("chat", "building"))).toBe(false);
    expect(canShareForUse(project("io", "ready", "failed"))).toBe(false);
  });

  it("speaks of trying the agent, not of an AI employee", () => {
    expect(levelLine(true)).toBe(LEVEL_LINE);
    expect(levelLine(false)).toBe(AGENT_LEVEL_LINE);
    expect(knowledgeLine(["Policies"], true, [], "only_me", false)).toBe(
      "People you share with can search Policies and its own documents through this agent.",
    );
    expect(knowledgeLine(["Policies"])).toBe("People you share with can search Policies through this AI employee.");
    expect(shareDescription(false, true)).toBe(
      "Share this agent with your organisation to try, and add colleagues who can change it with you.",
    );
    expect(shareDescription(false)).toBe("Add colleagues from your organisation who can change this agent with you.");
  });
});

describe("an approval in a shared agent's test session", () => {
  it("points to the person's own Approvals page", async () => {
    const { SharedApprovalLine, SHARED_APPROVAL_LINE } = await import("@/components/studio/approvals/agent-approvals");
    expect(SHARED_APPROVAL_LINE).toBe("This step needs an approval in your Approvals page.");
    const html = renderToStaticMarkup(createElement(SharedApprovalLine));
    expect(html).toContain(SHARED_APPROVAL_LINE);
    expect(html).toContain('href="/approvals"');
  });
});
