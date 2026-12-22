import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  addCoeditor,
  ALL_AGENTS_REACH,
  CAN_EDIT_BADGE,
  COEDITOR_LINE,
  COEDITOR_PLACEHOLDER,
  COEDITORS_TITLE,
  getCoeditors,
  isCollaborator,
  isEditor,
  leaveProject,
  OUTSIDE_TITLE,
  projectRole,
  removeCoeditor,
  type Coeditors,
} from "@/lib/data";
import { chatKindFor, loadEmployee } from "@/lib/employees";
import { SharePanel } from "@/components/studio/share-dialog";
import { SharingActions } from "@/components/studio/agent-header";
import { SharedRosterRow } from "@/components/studio/agent-row";
import { AGENT_TABS, tabsFor } from "@/components/studio/agent-tabs";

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

const data: Coeditors = {
  coeditors: [
    { share_id: "shr_1", user_id: "usr_2", email: "bo@example.com", live: true },
    { share_id: "shr_2", user_id: "usr_3", email: "cy@example.com", live: false },
  ],
  outside: [{ user_id: "usr_9", email: "dee@other.com" }],
};

describe("co-editor calls", () => {
  it("lists, adds and removes co-editors", async () => {
    let f = mockFetch(data);
    expect((await getCoeditors("prj_1")).coeditors).toHaveLength(2);
    expect(call(f)[0]).toBe("/api/agents/prj_1/coeditors");

    f = mockFetch(data, 201);
    await addCoeditor("prj_1", "bo@example.com");
    expect(call(f)[0]).toBe("/api/agents/prj_1/coeditors");
    expect(call(f)[1].method).toBe("POST");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ email: "bo@example.com" });

    f = mockFetch(null, 204);
    await removeCoeditor("prj_1", "shr_1");
    expect(call(f)[0]).toBe("/api/agents/prj_1/coeditors/shr_1");
    expect(call(f)[1].method).toBe("DELETE");
  });

  it("an editor leaves through coeditors/me, a collaborator through the collaborator route", async () => {
    let f = mockFetch(null, 204);
    await leaveProject("prj_1", "editor", "usr_2");
    expect(call(f)[0]).toBe("/api/agents/prj_1/coeditors/me");
    expect(call(f)[1].method).toBe("DELETE");
    f = mockFetch(null, 204);
    await leaveProject("prj_1", "collaborator", "usr_2");
    expect(call(f)[0]).toBe("/api/projects/prj_1/collaborators/usr_2");
  });
});

describe("roles", () => {
  const acc = (role: "owner" | "editor" | "collaborator") => ({ access: { role, ownerEmail: "ana@example.com" } });
  it("reads the role from the project's access", () => {
    expect(projectRole(acc("editor"))).toBe("editor");
    expect(projectRole(acc("collaborator"))).toBe("collaborator");
    expect(projectRole({})).toBe("owner");
    expect(projectRole(null)).toBe("owner");
    expect(isEditor(acc("editor"))).toBe(true);
    expect(isEditor(acc("owner"))).toBe(false);
  });

  it("treats an editor like a collaborator wherever owner-only controls hide", () => {
    expect(isCollaborator(acc("editor"))).toBe(true);
    expect(isCollaborator(acc("owner"))).toBe(false);
  });

  it("hides Runs and Deploy from an editor", () => {
    expect(tabsFor(false, true).map((t) => t.slug)).toEqual(["try", "learning", "setup"]);
    expect(tabsFor(false)).toBe(AGENT_TABS);
    expect(tabsFor(true, true).length).toBe(tabsFor(true).length);
  });
});

describe("Share dialog co-editors", () => {
  const panel = (over: object = {}) =>
    render(SharePanel, {
      coeditors: data,
      sharing: { helperAllowanceUsd: "5.00", helperAllowanceIsDefault: true, helperAllowanceDefaultUsd: "5.00", helpersSpentTodayUsd: "0.00" },
      email: "",
      busy: false,
      error: null,
      onEmail: noop,
      onAdd: noop,
      onRemoveCoeditor: noop,
      onRemove: noop,
      allowance: "",
      allowanceError: null,
      onAllowance: noop,
      onSaveAllowance: noop,
      ...over,
    });

  it("has the verbatim copy", () => {
    expect(COEDITORS_TITLE).toBe("Co-editors");
    expect(COEDITOR_PLACEHOLDER).toBe("Colleague's email");
    expect(COEDITOR_LINE).toBe("Co-editors change it through the builder and pay for their own building and tests.");
    expect(OUTSIDE_TITLE).toBe("Outside your organisation");
    expect(CAN_EDIT_BADGE).toBe("Can edit");
    expect(ALL_AGENTS_REACH).toBe("Your agents and the ones shared with you, at your level.");
  });

  it("lists co-editors with Remove, the field, and the line; no invite links", () => {
    const h = panel();
    expect(h).toContain("Co-editors");
    expect(h).toContain("bo@example.com");
    expect(h).toContain('aria-label="Remove bo@example.com"');
    expect(h).toContain("Colleague&#x27;s email");
    expect(h).toContain(COEDITOR_LINE);
    expect(h).not.toContain("invite link");
    expect(h).not.toContain("Create invite");
  });

  it("marks a co-editor who left the organisation", () => {
    expect(panel()).toContain("Left the organisation");
  });

  it("lists outside collaborators under their own title, with Remove and the allowance", () => {
    const h = panel();
    expect(h).toContain("Outside your organisation");
    expect(h).toContain("dee@other.com");
    expect(h).toContain("Daily helper allowance");
  });

  it("leaves out the outside section and allowance when nobody is outside", () => {
    const h = panel({ coeditors: { ...data, outside: [] } });
    expect(h).not.toContain("Outside your organisation");
    expect(h).not.toContain("Daily helper allowance");
  });

  it("says when there are no co-editors and shows errors", () => {
    const h = panel({ coeditors: { coeditors: [], outside: [] }, error: "An agent can have up to 10 co-editors." });
    expect(h).toContain("No co-editors yet.");
    expect(h).toContain("An agent can have up to 10 co-editors.");
  });
});

describe("headers and rows", () => {
  it("shows an editor who shared it, and Leave, but not Share", () => {
    const h = render(SharingActions, { access: { role: "editor", ownerEmail: "ana@example.com" }, onShare: noop, onLeave: noop });
    expect(h).toContain("Shared by ana@example.com");
    expect(h).toContain("Leave");
    expect(h).not.toContain(">Share<");
  });

  it("badges an agent shared for editing", () => {
    const row = (access?: string) =>
      render(SharedRosterRow, {
        project: { id: "prj_9", title: "Helper", status: "ready", ownerEmail: "ana@example.com", isEmployee: false, access },
      });
    expect(row("edit")).toContain("Can edit");
    expect(row("use")).not.toContain("Can edit");
    expect(row("collaborator")).not.toContain("Can edit");
  });
});

describe("an AI employee's chat by role", () => {
  it("gives helper mode to collaborators only; a co-editor uses it as themselves", () => {
    expect(chatKindFor("collaborator")).toBe("helper");
    expect(chatKindFor("editor")).toBe("person");
    expect(chatKindFor("use")).toBe("person");
    expect(chatKindFor("owner")).toBe("owner");
  });

  it("reads the person view by project id for an editor, like a collaborator's detail route", async () => {
    const f = mockFetch({ id: "emp_1", agent_id: "prj_1", name: "Helper", status: "active", chat_thread_id: "t", busy: false, access: "edit", routines: [], runs: [] });
    expect((await loadEmployee("prj_1", true))?.name).toBe("Helper");
    expect(call(f)[0]).toBe("/api/employees/prj_1");
  });
});
