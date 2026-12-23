import { describe, expect, it, vi, afterEach } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("sonner", () => ({ toast: () => {} }));

import * as org from "@/lib/organisation";
import type { HandoverCandidates, Organisation } from "@/lib/organisation";
import { FormerMembersList, thingsLine } from "@/components/studio/organisation/former-members-section";

const acme: Organisation = {
  id: "o1",
  name: "Acme",
  role: "admin",
  members: [
    { user_id: "u1", email: "me@acme.com", role: "admin", departments: [] },
    { user_id: "u2", email: "sam@acme.com", role: "member", departments: [] },
    { user_id: "u3", email: "kim@acme.com", role: "member", departments: [] },
  ],
  departments: [],
  invites: [],
};
const candidates: HandoverCandidates = {
  agents: [
    { id: "p1", title: "Support lead", kind: "employee", team_members: ["Triage", "Refunds"] },
    { id: "p2", title: "FAQ bot", kind: "agent", team_members: [] },
  ],
  skills: [{ id: "s1", name: "tone-guide" }],
};

afterEach(() => vi.unstubAllGlobals());

describe("handover helpers", () => {
  it("lists agents with the team a lead brings, then skills", () => {
    const items = org.handoverItems(candidates);
    expect(items.map((i) => [i.key, i.label, i.kind, i.detail])).toEqual([
      ["agent:p1", "Support lead", "AI employee", "Brings its team: Triage, Refunds"],
      ["agent:p2", "FAQ bot", "Agent", undefined],
      ["skill:s1", "tone-guide", "Skill", undefined],
    ]);
    expect(org.handoverItems({ agents: [], skills: [] })).toEqual([]);
  });

  it("offers every current member except the giver", () => {
    expect(org.receiverOptions(acme, "u2").map((m) => m.email)).toEqual(["me@acme.com", "kim@acme.com"]);
    // a former member isn't in the list, so everyone is offered
    expect(org.receiverOptions(acme, "gone")).toHaveLength(3);
  });

  it("builds the body from the ticked rows only", () => {
    const items = org.handoverItems(candidates);
    expect(org.handoverBody(items, new Set(["agent:p1", "skill:s1"]), "u3")).toEqual({
      to_user_id: "u3",
      project_ids: ["p1"],
      skill_ids: ["s1"],
    });
  });

  it("copy", () => {
    expect(org.HAND_OVER).toBe("Hand over");
    expect(org.handedOver("kim@acme.com")).toBe("Handed over to kim@acme.com.");
    expect(org.FORMER_MEMBERS).toBe("Things left by former members");
    expect(thingsLine(1)).toBe("1 thing shared with your organisation");
    expect(thingsLine(3)).toBe("3 things shared with your organisation");
  });
});

describe("handover calls", () => {
  it("getHandover returns null when nothing is shared (404) and the candidates otherwise", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Nothing of theirs is shared with your organisation." }), { status: 404 })),
    );
    expect(await org.getHandover("u2")).toBeNull();
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(candidates), { status: 200 })));
    expect(await org.getHandover("u2")).toEqual(candidates);
  });

  it("getHandover passes other failures on", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "Only an organisation admin can do that." }), { status: 403 })));
    await expect(org.getHandover("u2")).rejects.toThrow("Only an organisation admin can do that.");
  });

  it("removeStep: hand over when there is something, remove when nothing, stop on a failure", async () => {
    expect(await org.removeStep(async () => candidates)).toEqual({ kind: "handover", candidates });
    expect(await org.removeStep(async () => null)).toEqual({ kind: "remove" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "Only an organisation admin can do that." }), { status: 403 })));
    const failed = await org.removeStep(() => org.getHandover("u2"));
    expect(failed).toEqual({ kind: "error", message: "Only an organisation admin can do that." });
  });

  it("handOver posts the body; former members are listed", async () => {
    const calls: { url: string; init: RequestInit }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        calls.push({ url, init });
        return new Response(JSON.stringify(url.endsWith("former-members") ? [] : { message: "Handed over to kim@acme.com." }), { status: 200 });
      }),
    );
    const r = await org.handOver("u2", { to_user_id: "u3", project_ids: ["p1"], skill_ids: [] });
    expect(r.message).toBe("Handed over to kim@acme.com.");
    await org.getFormerMembers();
    expect(calls.map((c) => `${c.init.method} ${c.url}`)).toEqual([
      "POST /api/organisation/members/u2/handover",
      "GET /api/organisation/former-members",
    ]);
    expect(JSON.parse(calls[0].init.body as string)).toEqual({ to_user_id: "u3", project_ids: ["p1"], skill_ids: [] });
  });
});

describe("former members list", () => {
  it("shows each person with a Hand over button, and nothing when empty", () => {
    const h = renderToStaticMarkup(
      createElement(FormerMembersList, { people: [{ user_id: "x", email: "left@acme.com", things: 2 }], onHandOver: () => {} }),
    );
    expect(h).toContain(">Things left by former members<");
    expect(h).toContain("left@acme.com");
    expect(h).toContain("2 things shared with your organisation");
    expect(h).toContain(">Hand over<");
    expect(renderToStaticMarkup(createElement(FormerMembersList, { people: [], onHandOver: () => {} }))).toBe("");
  });
});
