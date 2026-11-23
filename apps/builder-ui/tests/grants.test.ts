import { describe, expect, it } from "vitest";
import { explain } from "../lib/grants";

describe("the permission review", () => {
  it("says what each action does, whether it changes anything and who approves it", () => {
    const s = explain({
      actions: [
        { action: "github.issues.get", connector: "GitHub", description: "Get an issue", writes: false, approved_by: [] },
        { action: "slack.messages.post", connector: "Slack", description: "Post a message", writes: true, approved_by: ["support_lead"] },
        { action: "helpdesk.tickets.create", connector: "Helpdesk", description: "Create a ticket", writes: true, approved_by: [] },
      ],
      side_effects: true,
      knowledge: "read",
      memory: "none",
    });
    expect(s.map((x) => x.risk)).toEqual(["reads", "writes", "writes", "reads"]);
    expect(s[0]).toEqual({ what: "GitHub: Get an issue", detail: "Reads only; changes nothing.", risk: "reads" });
    expect(s[1].detail).toContain("someone with the support_lead role must approve it first");
    expect(s[2].detail).toContain("without asking anyone first");
    expect(s[3].what).toBe("Search the knowledge base");
  });

  it("flags an action the catalog doesn't know", () => {
    const [s] = explain({
      actions: [{ action: "x.y", connector: "x", description: null, writes: null, approved_by: [] }],
      side_effects: false, knowledge: "none", memory: "read_write",
    });
    expect(s.risk).toBe("unknown");
  });

  it("shows events sent out and who approves, even with no connector", () => {
    const s = explain({
      actions: [],
      emits: [{ step: "send", destination: "webhook" }],
      approval_steps: [{ step: "approve", approver_roles: ["support_lead"] }],
      side_effects: true, knowledge: "none", memory: "none",
    });
    expect(s.map((x) => x.what)).toEqual(["Send a webhook event", "A person approves at approve"]);
    expect(s[0].risk).toBe("writes");
    expect(s[1].detail).toContain("support_lead");
  });
});
