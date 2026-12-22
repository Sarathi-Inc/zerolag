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

describe("budget and shares", () => {
  const withMoney = (budget: Organisation["budget"]): Organisation => {
    const o = make("admin");
    return {
      ...o,
      budget,
      members: o.members.map((m, i) => ({
        ...m,
        share_usd: i === 0 ? "20.00" : "5.00",
        share_is_default: i === 0,
        spent_today: i === 0 ? "0.00" : "1.25",
      })),
    };
  };
  const esc = (t: string) => t.replaceAll("'", "&#x27;");
  const totals = { share_ceiling_usd: "50.00", daily_cap_usd: "50.00", monthly_cap_usd: "900.00", spent_today: "1.25", spent_this_month: "30.10" };

  it("shows an admin the spend against the totals, and who sets them", () => {
    const h = view(withMoney(totals));
    expect(h).toContain(">Budget<");
    expect(h).toContain("$1.25 of $50.00");
    expect(h).toContain("$30.10 of $900.00");
    expect(h).toContain(esc(org.TOTALS_NOTE));
    expect(org.TOTALS_NOTE).toBe("Zerolag sets your organisation's totals.");
    expect(h).not.toContain(esc(org.NO_ORG_LIMIT));
  });

  it("says there is no organisation limit when a total is null", () => {
    const h = view(withMoney({ ...totals, monthly_cap_usd: null }));
    expect(org.NO_ORG_LIMIT).toBe("No organisation limit. Each person's share applies.");
    expect(h.split(esc(org.NO_ORG_LIMIT))).toHaveLength(2);
    expect(h).toContain("$30.10");
  });

  it("people show today's spend and an editable share: the amount, or empty for Default", () => {
    const h = view(withMoney(totals));
    expect(h).toContain("Today $1.25");
    expect(h).toContain('aria-label="Daily share for sam@acme.com"');
    expect(h).toMatch(/aria-label="Daily share for sam@acme.com"[^>]*value="5.00"/);
    expect(h).toMatch(/aria-label="Daily share for me@acme.com"[^>]*value=""/);
    expect(h).toContain('placeholder="Default"');
  });

  it("each share field shows the ceiling as its hint", () => {
    const h = view(withMoney(totals));
    expect(h.match(/Up to \$50.00/g)).toHaveLength(2);
    expect(org.shareHint("20.00")).toBe("Up to $20.00");
  });

  it("a share above the ceiling rejects with the API's sentence, for the field to show", async () => {
    const sentence = "A share can't be more than $20.00. Zerolag sets your organisation's totals.";
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: sentence }), { status: 400 })));
    await expect(org.setMemberShare("u2", "25.00")).rejects.toThrow(sentence);
  });

  it("a member sees no budget, no shares and no spend", () => {
    const h = view(make("member"));
    expect(h).not.toContain(">Budget<");
    expect(h).not.toContain("Daily share for");
    expect(h).not.toContain("Today $");
  });

  it("parseShare: amounts, empty, and refusals", () => {
    expect(org.parseShare("")).toBeNull();
    expect(org.parseShare("5")).toBe("5.00");
    expect(org.parseShare("$7.5")).toBe("7.50");
    expect(org.parseShare("0")).toBe("0.00");
    for (const bad of ["-1", "1.234", "abc", "10000.01", "1e3", "default"]) expect(org.parseShare(bad)).toBeUndefined();
  });

  it("shareCommit never clears: bad or emptied text is invalid, unchanged text does nothing", () => {
    const set = { share_usd: "5.00", share_is_default: false };
    const dflt = { share_usd: "20.00", share_is_default: true };
    expect(org.shareCommit("7", set)).toEqual({ kind: "set", cap: "7.00" });
    expect(org.shareCommit("5", set)).toEqual({ kind: "none" });
    expect(org.shareCommit("abc", set)).toEqual({ kind: "invalid" });
    expect(org.shareCommit("", set)).toEqual({ kind: "invalid" });
    expect(org.shareCommit("", dflt)).toEqual({ kind: "none" });
    expect(org.shareCommit("abc", dflt)).toEqual({ kind: "invalid" });
    expect(org.shareCommit("20", dflt)).toEqual({ kind: "set", cap: "20.00" });
    expect(org.SHARE_INVALID).toBe("Enter an amount like 5.00, or choose Default.");
  });

  it("the share field is text, so bad text reaches the check; Default clears explicitly", () => {
    const h = view(withMoney(totals));
    const field = h.match(/<input[^>]*aria-label="Daily share for sam@acme.com"[^>]*>/)?.[0] ?? "";
    expect(field).toContain('type="text"');
    expect(field).toContain('inputMode="decimal"');
    expect(h).not.toMatch(/type="number"/);
    // Only a share that isn't the default offers Default.
    expect(h).toContain('aria-label="Default share for sam@acme.com"');
    expect(h).not.toContain('aria-label="Default share for me@acme.com"');
  });

  it("a person's own ceiling, when the API gives one, is their hint", () => {
    const o = withMoney(totals);
    o.members[1] = { ...o.members[1], share_ceiling_usd: "2.00" };
    const h = view(o);
    expect(h).toContain("Up to $2.00");
    expect(h).toContain("Up to $50.00");
  });

  it("spendLine", () => {
    expect(org.spendLine("1.25", "50.00")).toBe("$1.25 of $50.00");
    expect(org.spendLine("1.25", null)).toBe("$1.25");
  });

  it("setMemberShare puts the amount, or null for the default", async () => {
    const calls = stubFetch();
    await org.setMemberShare("u2", "5.00");
    await org.setMemberShare("u2", null);
    expect(calls.map((c) => `${c.init.method} ${c.url}`)).toEqual([
      "PUT /api/organisation/members/u2/share",
      "PUT /api/organisation/members/u2/share",
    ]);
    expect(JSON.parse(calls[0].init.body as string)).toEqual({ daily_cap_usd: "5.00" });
    expect(JSON.parse(calls[1].init.body as string)).toEqual({ daily_cap_usd: null });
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
