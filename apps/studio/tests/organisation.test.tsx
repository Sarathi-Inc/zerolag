import { describe, expect, it, vi, afterEach } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("sonner", () => ({ toast: () => {} }));
vi.mock("@/components/studio/session", () => ({ useRefreshSession: () => async () => {} }));

import { OrganisationView } from "@/components/studio/organisation/organisation-view";
import { organisationView } from "@/components/studio/organisation/organisation-page";
import { InviteNotices } from "@/components/studio/home/invite-notice";
import * as org from "@/lib/organisation";
import type { Organisation } from "@/lib/organisation";

const EVERYONE = "d-all";
const make = (role: "admin" | "member"): Organisation => ({
  id: "o1",
  name: "Acme",
  role,
  members: [
    { user_id: "u1", email: "me@acme.com", role, departments: [EVERYONE] },
    { user_id: "u2", email: "sam@acme.com", role: "member", departments: [EVERYONE, "d-sales"] },
  ],
  departments: [
    { id: "d-sales", name: "Sales", is_default: false, member_ids: ["u2"] },
    { id: EVERYONE, name: "Everyone", is_default: true, member_ids: ["u1", "u2"] },
  ],
  invites: role === "admin" ? [{ id: "i1", email: "new@acme.com", role: "member", created_at: "", expires_at: "" }] : [],
});
const view = (o: Organisation) =>
  renderToStaticMarkup(createElement(OrganisationView, { org: o, selfId: "u1", reload: async () => {} }));

afterEach(() => vi.unstubAllGlobals());

function stubFetch() {
  const calls: { url: string; init: RequestInit }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      calls.push({ url, init });
      return new Response("{}", { status: 200 });
    }),
  );
  return calls;
}

describe("Organisation page", () => {
  it("shows name, people and departments to an admin, with invites", () => {
    const h = view(make("admin"));
    for (const s of ["Name", "People", "Departments"]) expect(h).toContain(`>${s}<`);
    expect(h).toContain('aria-label="Invite by email"');
    expect(h).toContain("new@acme.com");
    expect(h).toContain("Withdraw");
    expect(h).toContain('aria-label="Role for sam@acme.com"');
    expect(h).toContain("Remove");
    expect(h).toContain("Leave organisation");
  });

  it("shows a member no invite field, no role controls and no editing", () => {
    const h = view(make("member"));
    expect(h).not.toContain("Invite by email");
    expect(h).not.toContain("<select");
    expect(h).not.toContain("Remove");
    expect(h).not.toContain("Withdraw");
    expect(h).not.toContain('aria-label="Organisation name"');
    expect(h).not.toContain("Add department");
    expect(h).toContain("Leave organisation");
    expect(h).toContain("sam@acme.com");
  });

  it("lists Everyone first with its note and no rename or delete", () => {
    const h = view(make("admin"));
    expect(h.indexOf("Everyone")).toBeLessThan(h.indexOf("Sales"));
    expect(h).toContain("Everyone in your organisation");
    // one Edit and one Delete, for Sales only
    expect(h.match(/>Edit</g)).toHaveLength(1);
    expect(h.match(/>Delete</g)).toHaveLength(1);
  });

  it("calls nothing on render: Remove and Leave wait behind a confirmation", () => {
    const calls = stubFetch();
    view(make("admin"));
    expect(calls).toEqual([]);
    expect(org.LEAVE_CONFIRM).toBe("You'll move to an organisation of your own. Your things come with you.");
  });
});

describe("organisation calls", () => {
  it("invite posts email and role", async () => {
    const calls = stubFetch();
    await org.inviteMember("a@b.co", "admin");
    expect(calls[0].url).toBe("/api/organisation/invites");
    expect(calls[0].init.method).toBe("POST");
    expect(JSON.parse(calls[0].init.body as string)).toEqual({ email: "a@b.co", role: "admin" });
  });

  it("accept, decline and leave send a JSON body", async () => {
    const calls = stubFetch();
    await org.acceptInvite("i1");
    await org.declineInvite("i1");
    await org.leaveOrganisation();
    expect(calls.map((c) => c.url)).toEqual([
      "/api/organisation/invites/i1/accept",
      "/api/organisation/invites/i1/decline",
      "/api/organisation/leave",
    ]);
    for (const c of calls) expect(c.init.body).toBe("{}");
  });

  it("department routes", async () => {
    const calls = stubFetch();
    await org.createDepartment("Ops");
    await org.setDepartmentMembers("d1", ["u1"]);
    await org.removeMember("u2");
    expect(calls.map((c) => `${c.init.method} ${c.url}`)).toEqual([
      "POST /api/organisation/departments",
      "PUT /api/organisation/departments/d1/members",
      "DELETE /api/organisation/members/u2",
    ]);
  });

  it("Join accepts, then refreshes me", async () => {
    const calls = stubFetch();
    const refresh = vi.fn(async () => {});
    expect(await org.joinInvite("i1", refresh)).toBe(true);
    expect(calls[0].url).toBe("/api/organisation/invites/i1/accept");
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("a failed refresh after Join is not a failed Join", async () => {
    stubFetch();
    expect(await org.joinInvite("i1", async () => { throw new Error("down"); })).toBe(false);
  });

  it("a failed accept still throws", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "That invite has expired. Ask for a new one." }), { status: 410 })));
    await expect(org.joinInvite("i1", async () => {})).rejects.toThrow("That invite has expired.");
  });

  it("confirmed Remove deletes the member, then reloads", async () => {
    const calls = stubFetch();
    const reload = vi.fn(async () => {});
    await org.removeAndReload("u2", reload);
    expect(`${calls[0].init.method} ${calls[0].url}`).toBe("DELETE /api/organisation/members/u2");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("confirmed Leave posts {} then refreshes me", async () => {
    const calls = stubFetch();
    const refresh = vi.fn(async () => {});
    await org.leaveAndRefresh(refresh);
    expect(`${calls[0].init.method} ${calls[0].url}`).toBe("POST /api/organisation/leave");
    expect(calls[0].init.body).toBe("{}");
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("hides Leave organisation when the person is the only member", () => {
    const solo = { ...make("admin"), members: [make("admin").members[0]], invites: [] };
    expect(view(solo)).not.toContain("Leave organisation");
  });

  it("the view is keyed by organisation id, so another organisation resets its form state", () => {
    const a = organisationView(make("admin"), "u1", async () => {});
    const b = organisationView({ ...make("admin"), id: "o2" }, "u1", async () => {});
    expect(a.key).toBe("o1");
    expect(b.key).toBe("o2");
  });
});

describe("Home invite notice", () => {
  const invite = { id: "i1", organisation_name: "Acme", invited_by_email: "boss@acme.com", role: "member" as const, expires_at: "" };
  it("shows the exact copy and both buttons", () => {
    const h = renderToStaticMarkup(createElement(InviteNotices, { invites: [invite] }));
    expect(h).toContain("boss@acme.com invited you to join Acme.");
    expect(h).toContain(">Join<");
    expect(h).toContain(">Decline<");
    expect(h).toContain("Your agents, AI employees and memory come with you and stay private.");
  });
  it("says Someone when the inviter's account is gone", () => {
    const h = renderToStaticMarkup(createElement(InviteNotices, { invites: [{ ...invite, invited_by_email: null }] }));
    expect(h).toContain("Someone invited you to join Acme.");
    expect(org.inviteLine(null, "Acme")).toBe("Someone invited you to join Acme.");
  });
  it("shows nothing without invites", () => {
    expect(renderToStaticMarkup(createElement(InviteNotices, { invites: [] }))).toBe("");
  });
});
