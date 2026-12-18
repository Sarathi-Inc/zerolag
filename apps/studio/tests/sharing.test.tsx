import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { safeNext, withNext } from "@/lib/api";
import {
  acceptInvite,
  agentShareLine,
  cancelInviteLink,
  createInviteLink,
  getSharing,
  isCollaborator,
  listSharedProjects,
  previewInvite,
  removeCollaborator,
  SHARE_NOTE,
  type Changes,
  type Improvement,
  type InvitePreview,
  type Sharing,
} from "@/lib/data";
import { SharePanel, expiresText } from "@/components/studio/share-dialog";
import { InviteView } from "@/components/studio/invite-view";
import { ConversationSharing, SharingActions } from "@/components/studio/agent-header";
import { SharedRosterRow } from "@/components/studio/agent-row";
import { OwnerOnly, OWNER_ONLY_DEPLOY } from "@/components/studio/owner-only";
import { ChangesList, changeLineText } from "@/components/studio/project-changes";
import { ImprovePanelView, OWNER_APPROVES, triggerText } from "@/components/studio/improve-panel";
import { whoText } from "@/components/studio/project-feedback";
import { caseSourceText } from "@/components/studio/saved-tests";
import { Checklist } from "@/components/studio/knowledge/checklist";
import { DocumentTable } from "@/components/studio/knowledge/document-table";
import { Message } from "@/components/studio/message";

const mockFetch = (body: unknown, status = 200) => {
  const f = vi.fn(async () => new Response(status === 204 ? null : JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
};
const call = (f: ReturnType<typeof mockFetch>) => f.mock.calls[0] as unknown as [string, RequestInit];
const noop = () => {};
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const render = (el: (p: any) => ReactElement | null, props: object) => renderToStaticMarkup(createElement(el, props));

afterEach(() => vi.unstubAllGlobals());

const imp0 = {
  id: "i1",
  status: "review",
  stage: null,
  attempt: 1,
  maxAttempts: 3,
  baseVersion: 1,
  proposedVersion: 2,
  sentence: "Greets people by name.",
  oldRules: "",
  newRules: "",
  diff: [],
  livePassed: 1,
  liveTotal: 1,
  candidatePassed: 1,
  candidateTotal: 1,
  regressions: 0,
  results: [],
  feedback: [],
  error: null,
  canApprove: false,
  approveBlocked: null,
  canRetry: false,
  trigger: "collaborator",
  askReason:
    "A collaborator shaped this change (their feedback, saved tests or version), not you. Editing or removing a collaborator's saved test makes it yours.",
  createdAt: "2026-12-10T10:00:00Z",
  finishedAt: null,
} as unknown as Improvement;

const sharing: Sharing = {
  collaborators: [{ userId: "usr_2", email: "bo@example.com", addedAt: "2026-12-14T10:00:00Z" }],
  links: [{ id: "lnk_1", createdAt: "2026-12-15T10:00:00Z", expiresAt: "2026-12-22T10:00:00Z" }],
  helperAllowanceUsd: "5.00",
  helperAllowanceIsDefault: true,
  helperAllowanceDefaultUsd: "5.00",
  helpersSpentTodayUsd: "0.00",
};

describe("sharing data", () => {
  it("calls the sharing routes with JSON bodies", async () => {
    let f = mockFetch(sharing);
    expect(await getSharing("prj_1")).toEqual(sharing);
    expect(call(f)[0]).toBe("/api/projects/prj_1/sharing");

    f = mockFetch({ id: "lnk_2", url: "https://zl.test/invite/abc", expiresAt: "2026-12-22T10:00:00Z" }, 201);
    expect((await createInviteLink("prj_1")).url).toBe("https://zl.test/invite/abc");
    expect(call(f)[0]).toBe("/api/projects/prj_1/invite-links");
    expect(call(f)[1].method).toBe("POST");
    expect(call(f)[1].body).toBe("{}");

    f = mockFetch(null, 204);
    await cancelInviteLink("prj_1", "lnk_1");
    expect(call(f)[0]).toBe("/api/projects/prj_1/invite-links/lnk_1");
    expect(call(f)[1].method).toBe("DELETE");

    f = mockFetch(null, 204);
    await removeCollaborator("prj_1", "usr_2");
    expect(call(f)[0]).toBe("/api/projects/prj_1/collaborators/usr_2");
    expect(call(f)[1].method).toBe("DELETE");
  });

  it("sends the invite token in the body", async () => {
    let f = mockFetch({ state: "ok", message: "", agentTitle: "Helper", ownerEmail: "ana@example.com", projectId: "prj_1" });
    expect((await previewInvite("tok_1")).agentTitle).toBe("Helper");
    expect(call(f)[0]).toBe("/api/invites/preview");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ token: "tok_1" });

    f = mockFetch({ projectId: "prj_1" });
    expect(await acceptInvite("tok_1")).toBe("prj_1");
    expect(call(f)[0]).toBe("/api/invites/accept");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ token: "tok_1" });
  });

  it("lists agents shared with me", async () => {
    const f = mockFetch([{ id: "prj_9", title: "Helper", status: "ready", updatedAt: "2026-12-15T10:00:00Z", messageCount: 3, ownerEmail: "ana@example.com" }]);
    expect((await listSharedProjects())[0].ownerEmail).toBe("ana@example.com");
    expect(call(f)[0]).toBe("/api/projects/shared");
  });

  it("knows a collaborator from the project's access", () => {
    expect(isCollaborator({ access: { role: "collaborator", ownerEmail: "ana@example.com" } })).toBe(true);
    expect(isCollaborator({ access: { role: "owner", ownerEmail: "ana@example.com" } })).toBe(false);
    expect(isCollaborator({})).toBe(false);
    expect(isCollaborator(null)).toBe(false);
  });

  it("leaves out the owner's share line when the numbers are hidden", () => {
    const today = { spentUsd: 1, accountSpentUsd: null, capUsd: null, agentSpentUsd: null, agentCapUsd: null, resetsAt: "" };
    expect(agentShareLine(today)).toBeNull();
  });
});

describe("Share dialog", () => {
  const panel = (over: object = {}) =>
    render(SharePanel, {
      sharing,
      newUrl: null,
      busy: false,
      error: null,
      onCreate: noop,
      onCopy: noop,
      onRemove: noop,
      onCancelLink: noop,
      ...over,
    });

  it("lists collaborators and open links, with the note", () => {
    const h = panel();
    expect(h).toContain("Create invite link");
    expect(h).toContain("bo@example.com");
    expect(h).toContain("Remove");
    expect(h).toContain(expiresText("2026-12-22T10:00:00Z"));
    expect(h).toContain("Cancel");
    expect(h).toContain(SHARE_NOTE);
    expect(SHARE_NOTE).toBe("Anyone who opens this link while signed in can help with this agent. It works once and expires in 7 days.");
  });

  it("shows a new link with Copy", () => {
    const h = panel({ newUrl: "https://zl.test/invite/abc" });
    expect(h).toContain("https://zl.test/invite/abc");
    expect(h).toContain("Copy");
  });

  it("says when nobody is invited yet, and shows errors", () => {
    const h = panel({ sharing: { collaborators: [], links: [] }, error: "This agent already has 10 collaborators." });
    expect(h).toContain("No collaborators yet");
    expect(h).toContain("This agent already has 10 collaborators.");
    expect(h).toContain('role="alert"');
  });

  it("dates a link's expiry", () => {
    expect(expiresText("2026-12-22T10:00:00Z")).toBe("Expires 22 Dec 2026");
  });
});

describe("Invite page", () => {
  const preview = (over: Partial<InvitePreview> = {}): InvitePreview => ({
    state: "ok",
    message: "",
    agentTitle: "Order helper",
    ownerEmail: "ana@example.com",
    projectId: "prj_1",
    ...over,
  });
  const view = (over: object = {}) => render(InviteView, { preview: preview(), busy: false, error: null, onJoin: noop, ...over });

  it("asks to join an agent", () => {
    const h = view();
    expect(h).toContain("Join Order helper as a collaborator?");
    expect(h).toContain("Shared by ana@example.com");
    expect(h).toContain("Join");
  });

  it.each([
    ["expired", "This invite link has expired."],
    ["used", "This invite link has already been used."],
    ["cancelled", "This invite link was cancelled."],
    ["full", "This agent already has 10 collaborators."],
  ] as const)("shows the %s sentence without Join", (state, message) => {
    const dead = state === "expired" || state === "used" || state === "cancelled";
    const h = view({
      preview: preview({ state, message, ...(dead ? { agentTitle: null, ownerEmail: null, projectId: null } : {}) }),
    });
    expect(h).toContain(message.replace("'", "&#x27;"));
    expect(h).not.toContain(">Join<");
  });

  it("opens your own agent instead of joining it", () => {
    const h = view({ preview: preview({ state: "own", message: "This is your own agent." }) });
    expect(h).toContain("This is your own agent.");
    expect(h).toContain('href="/agents/prj_1"');
    expect(h).not.toContain(">Join<");
  });

  it("shows a missing link's sentence", () => {
    const h = view({ preview: null, error: "This invite link isn't valid." });
    expect(h).toContain("This invite link isn&#x27;t valid.");
  });
});

describe("Agent header sharing", () => {
  it("offers Share to the owner", () => {
    const h = render(SharingActions, { access: { role: "owner", ownerEmail: "ana@example.com" }, onShare: noop, onLeave: noop });
    expect(h).toContain("Share");
    expect(h).not.toContain("Leave");
  });

  it("shows who shared it and Leave to a collaborator", () => {
    const h = render(SharingActions, { access: { role: "collaborator", ownerEmail: "ana@example.com" }, onShare: noop, onLeave: noop });
    expect(h).toContain("Shared by ana@example.com");
    expect(h).toContain("Leave");
    expect(h).not.toContain(">Share<");
  });
});

describe("Builder conversation sharing", () => {
  it("shows who shared it and Leave to a collaborator", () => {
    const h = render(ConversationSharing, { access: { role: "collaborator", ownerEmail: "ana@example.com" }, onLeave: noop });
    expect(h).toContain("Shared by ana@example.com");
    expect(h).toContain("Leave");
  });

  it("shows the owner nothing", () => {
    const h = render(ConversationSharing, { access: { role: "owner", ownerEmail: "ana@example.com" }, onLeave: noop });
    expect(h).toBe("");
  });
});

describe("Shared with me", () => {
  it("shows the agent and its owner", () => {
    const h = render(SharedRosterRow, {
      project: { id: "prj_9", title: "Order helper", status: "ready", updatedAt: "2026-12-15T10:00:00Z", messageCount: 3, ownerEmail: "ana@example.com", isEmployee: false },
    });
    expect(h).toContain("Order helper");
    expect(h).not.toContain("AI employee");
    expect(h).toContain("Shared by ana@example.com");
    expect(h).toContain('href="/agents/prj_9"');
  });

  it("marks a shared AI employee", () => {
    const h = render(SharedRosterRow, {
      project: { id: "prj_8", title: "Ops helper", status: "ready", updatedAt: "2026-12-15T10:00:00Z", messageCount: 3, ownerEmail: "ana@example.com", isEmployee: true },
    });
    expect(h).toContain("AI employee");
  });
});

describe("owner-only controls for a collaborator", () => {
  it("says only the owner deploys", () => {
    const h = render(OwnerOnly, { text: OWNER_ONLY_DEPLOY });
    expect(h).toContain("Only the agent&#x27;s owner can deploy it");
  });

  const changes: Changes = {
    current: 2,
    live: null,
    versions: [
      { number: 2, kind: "build", summary: "Changed the tone", createdAt: "2026-12-08T10:00:00Z", planVersion: 2, casesPassed: 4, casesTotal: 5 },
      { number: 1, kind: "build", summary: "First plan", createdAt: "2026-12-06T10:00:00Z", planVersion: 1, casesPassed: 3, casesTotal: 3 },
    ],
    changes: [
      { id: "c1", kind: "version", summary: "Changed the tone", versionNumber: 2, createdAt: "2026-12-08T10:00:00Z", actor: "collaborator" },
      { id: "c2", kind: "case_added", summary: "Added a saved test case.", versionNumber: null, createdAt: "2026-12-08T11:00:00Z", actor: "collaborator" },
    ],
  };

  it("hides Go back, and names a collaborator's changes", () => {
    const h = render(ChangesList, { data: changes, busy: false, goBack: true, canRevert: false, onRevert: noop });
    expect(h).not.toContain("Go back to v1");
    expect(h).toContain("Added a saved test case. · by a collaborator");
    expect(h).toContain("By a collaborator");
    expect(render(ChangesList, { data: changes, busy: false, goBack: true, onRevert: noop })).toContain("Go back to v1");
  });

  const imp = imp0;

  it("hides Approve and says the owner approves", () => {
    const h = render(ImprovePanelView, {
      latest: { improvement: imp, waitingFixes: 0, suggest: false },
      sentence: "Greets people by name.",
      busy: false,
      error: null,
      collaborator: true,
      onSentence: noop,
      onStart: noop,
      onApprove: noop,
      onRetry: noop,
      onDiscard: noop,
    });
    expect(h).not.toContain(">Approve<");
    expect(h).toContain(OWNER_APPROVES.replace("'", "&#x27;"));
    expect(h).toContain("Started by a collaborator");
    expect(h).toContain("A collaborator shaped this change");
  });

  it("keeps knowledge read-only", () => {
    const h = render(Checklist, {
      connected: [{ id: "kb1", name: "Policies", enabled: true, documents: [] }],
      available: [],
      onBase: noop,
      onDocument: noop,
      onConnect: noop,
      pending: () => false,
      readOnly: true,
    });
    expect(h).not.toContain("Add a collection");
    expect(h).toContain("disabled");
    const t = render(DocumentTable, {
      documents: [{ id: "d1", title: "Refunds.pdf", filename: "Refunds.pdf", status: "ready", pages: 2, created_at: "2026-12-01T00:00:00Z", cost_usd: 0 }],
      onChanged: noop,
      readOnly: true,
    });
    expect(t).toContain("Refunds.pdf");
    expect(t).not.toContain("Delete Refunds.pdf");
  });
});

describe("collaborator labels", () => {
  it("names a collaborator wherever their work shows", () => {
    expect(whoText({ source: "collaborator" })).toBe("A collaborator");
    expect(whoText({ source: "owner" })).toBe("You");
    expect(triggerText("collaborator")).toBe("Started by a collaborator");
    expect(triggerText("owner")).toBe("Started by you");
    expect(caseSourceText("collaborator")).toBe("a collaborator");
    expect(caseSourceText("build")).toBe("build");
  });

  it("names the owner's AI tool wherever a personal token's work shows", () => {
    expect(whoText({ source: "token" })).toBe("Your AI tool");
    expect(whoText({ source: "token" }, true)).toBe("The owner's AI tool");
    expect(triggerText("token")).toBe("Started from your AI tool");
    expect(triggerText("token", true)).toBe("Started from the owner's AI tool");
    expect(caseSourceText("token")).toBe("your AI tool");
    expect(caseSourceText("token", true)).toBe("the owner's AI tool");
    expect(changeLineText({ summary: "Added a saved test case.", actor: "token" }, "2h ago")).toBe(
      "Added a saved test case. · from your AI tool · 2h ago",
    );
  });

  it("shows who wrote a builder message", () => {
    const h = render(Message, { role: "user", author: "bo@example.com", children: "Make it shorter" });
    expect(h).toContain("From bo@example.com");
    expect(render(Message, { role: "user", children: "Make it shorter" })).not.toContain("From ");
  });
});

describe("who-did-what for a collaborator reading it", () => {
  it("feedback: the owner's is the owner's, never 'You'", () => {
    expect(whoText({ source: "owner" }, true)).toBe("The owner");
    expect(whoText({ source: "collaborator" }, true)).toBe("A collaborator");
    expect(whoText({ source: "caller" }, true)).toBe("A user");
    expect(whoText({ source: "owner" }, false)).toBe("You");
  });

  it("improvements: started by the owner", () => {
    expect(triggerText("owner", true)).toBe("Started by the owner");
    expect(triggerText("collaborator", true)).toBe("Started by a collaborator");
    expect(triggerText("weekly", true)).toBe("Started by itself: the weekly check found a test that broke");
    expect(triggerText("owner")).toBe("Started by you");
  });

  it("Changes lines name the owner", () => {
    expect(changeLineText({ summary: "Added a saved test case.", actor: "owner" }, "2h ago", true)).toBe(
      "Added a saved test case. · by the owner · 2h ago",
    );
    expect(changeLineText({ summary: "Added a saved test case.", actor: "collaborator" }, "2h ago", true)).toBe(
      "Added a saved test case. · by a collaborator · 2h ago",
    );
    expect(changeLineText({ summary: "Added a saved test case.", actor: "owner" }, "2h ago")).toBe("Added a saved test case. · 2h ago");
  });

  it("saved tests: the owner's read 'the owner'", () => {
    expect(caseSourceText("owner", true)).toBe("the owner");
    expect(caseSourceText("collaborator", true)).toBe("a collaborator");
    expect(caseSourceText("build", true)).toBe("build");
    expect(caseSourceText("owner")).toBe("owner");
  });

  it("a proposal's feedback and trigger read from the collaborator's side", () => {
    const fbItem = { id: "f1", source: "owner", rating: "down", statusText: "Proposed", correction: null };
    const h = render(ImprovePanelView, {
      latest: { improvement: { ...imp0, trigger: "owner", feedback: [fbItem] }, waitingFixes: 0, suggest: false },
      sentence: "x",
      busy: false,
      error: null,
      collaborator: true,
      onSentence: noop,
      onStart: noop,
      onApprove: noop,
      onRetry: noop,
      onDiscard: noop,
    });
    expect(h).toContain("The owner");
    expect(h).toContain("Started by the owner");
    expect(h).not.toContain(">You<");
  });
});

describe("safeNext", () => {
  it("keeps same-origin paths only", () => {
    expect(safeNext("/invite/x", "/home")).toBe("/invite/x");
    expect(safeNext("https://evil.test", "/home")).toBe("/home");
    expect(safeNext("//evil.test", "/home")).toBe("/home");
  });

  it("carries a safe next on through sign-up and onboarding", () => {
    expect(withNext("/sign-up", "/invite/abc")).toBe("/sign-up?next=%2Finvite%2Fabc");
    expect(withNext("/onboarding", "https://evil.test")).toBe("/onboarding");
    expect(withNext("/onboarding", "//evil.test")).toBe("/onboarding");
    expect(withNext("/onboarding", null)).toBe("/onboarding");
  });
});
