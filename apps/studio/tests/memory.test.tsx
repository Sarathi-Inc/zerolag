import { describe, expect, it, vi, afterEach } from "vitest";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));

import { MessageView } from "@/components/studio/assistant/message-view";
import { MemoryList } from "@/components/studio/memory/memory-list";
import { startThread, type Msg } from "@/lib/assistant";
import { MemoryWaiting } from "@/components/studio/memory/memory-waiting";
import {
  FILTERS,
  FULL_WARNING,
  approveMemory,
  countLine,
  filterMemories,
  sourceLine,
  kindLabel,
  appliesLabel,
  notifyIfMemoryMessages,
  onMemoryChanged,
  rejectMemory,
  type MemoryRow,
} from "@/lib/memory";

const msg = (kind: Msg["kind"], body: Record<string, unknown>): Msg => ({
  id: "m1",
  role: "assistant",
  kind,
  body,
  created_at: "2026-12-06T10:00:00Z",
});
const html = (m: Msg) => renderToStaticMarkup(createElement(MessageView, { msg: m, all: [m] }));

const row = (over: Partial<MemoryRow>): MemoryRow => ({
  id: "r1",
  text: "Prefers short answers",
  kind: "preference",
  applies_to: "always",
  applies_label: "Everywhere",
  basis: "stated",
  sensitive: false,
  status: "active",
  locked: false,
  pinned: false,
  source_kind: "agent",
  agent: "Delegate",
  thread_id: null,
  removes_id: null,
  replaces_text: null,
  closes: false,
  conflicts_with: null,
  created_at: "2026-12-01T10:00:00Z",
  valid_from: "2026-12-01T10:00:00Z",
  valid_to: null,
  last_used_at: null,
  used_by: [],
  ...over,
});
const page = (rows: MemoryRow[], count = rows.length) =>
  renderToStaticMarkup(createElement(MemoryList, { memories: rows, count, onChanged: () => {} }));

afterEach(() => vi.unstubAllGlobals());

describe("memory chat messages", () => {
  it("saved shows Noted and Undo", () => {
    const out = html(msg("memory", { action: "saved", memory_id: "x", text: "Likes tea" }));
    expect(out).toContain("Noted: Likes tea");
    expect(out).toContain("Undo");
    expect(out).not.toContain("was:");
  });
  it("saved shows what it replaced", () => {
    const out = html(msg("memory", { action: "saved", memory_id: "x", text: "Likes tea", was: "Likes coffee" }));
    expect(out).toContain("was: Likes coffee");
  });
  it("forgotten shows only the count", () => {
    expect(html(msg("memory", { action: "forgotten", count: 1 }))).toContain("Forgotten 1 memory.");
    expect(html(msg("memory", { action: "forgotten", count: 3 }))).toContain("Forgotten 3 memories.");
  });
  it("deleted is a muted line with no buttons", () => {
    const out = html(msg("memory", { action: "deleted" }));
    expect(out).toContain("Memory deleted.");
    expect(out).not.toContain("<button");
  });
  it("a waiting replacement shows what it replaces", () => {
    const out = html(msg("memory", { action: "waiting", memory_id: "x", text: "Lives in Rome", was: "Lives in Paris" }));
    expect(out).toContain("Replaces: Lives in Paris");
    const plain = html(msg("memory", { action: "waiting", memory_id: "x", text: "Likes tea", was: null }));
    expect(plain).not.toContain("Replaces:");
  });
  it("waiting has Approve and Reject", () => {
    const out = html(msg("memory", { action: "waiting", memory_id: "x", text: "Likes tea" }));
    expect(out).toContain("Remember this?");
    expect(out).toContain("Approve");
    expect(out).toContain("Reject");
  });
  it("removal waiting asks to forget", () => {
    const out = html(msg("memory", { action: "removal_waiting", memory_id: "x", text: "Likes tea" }));
    expect(out).toContain("Forget this?");
  });
});

describe("memory page", () => {
  it("lists what it remembers with a group filter and the count, and hides Waiting when empty", () => {
    const out = page([row({ id: "a" }), row({ id: "b", kind: "person", text: "Sam is my manager" })]);
    expect(out).toContain("What it remembers");
    expect(out).toContain("2 of 500");
    for (const label of ["All", "How you like things", "People", "Facts", "Corrections"]) expect(out).toContain(`>${label}</button>`);
    expect(out).toContain('aria-pressed="true"');
    expect(out).toContain("Prefers short answers");
    expect(out).toContain("Sam is my manager");
    expect(out).not.toContain("Waiting for you");
    expect(out).not.toContain("Your company");
  });
  it("maps each stored kind to its group", () => {
    expect(kindLabel("preference")).toBe("How you like things");
    expect(kindLabel("person")).toBe("People");
    expect(kindLabel("fact")).toBe("Facts");
    expect(kindLabel("correction")).toBe("Corrections");
    expect(FILTERS.map((f) => f.value)).toEqual(["all", "preference", "person", "fact", "correction"]);
  });
  it("filters to one group, pinned and locked first", () => {
    const rows = [
      row({ id: "a", kind: "fact" }),
      row({ id: "b", kind: "person" }),
      row({ id: "c", kind: "fact", locked: true, pinned: true }),
      row({ id: "d", kind: "fact", status: "waiting" }),
    ];
    expect(filterMemories(rows, "all").map((r) => r.id)).toEqual(["c", "a", "b"]);
    expect(filterMemories(rows, "fact").map((r) => r.id)).toEqual(["c", "a"]);
    expect(filterMemories(rows, "correction")).toEqual([]);
  });
  it("says where each memory came from", () => {
    const at = "2026-12-09T10:00:00Z";
    expect(sourceLine(row({ source_kind: "owner", agent: "You", created_at: at }))).toBe("You added this · 9 Dec");
    expect(sourceLine(row({ source_kind: "chat", agent: "Delegate", thread_id: "t1", created_at: at }))).toBe(
      "Learned in a Delegate task · 9 Dec",
    );
    expect(sourceLine(row({ source_kind: "chat", agent: "Ava", agent_id: "prj_ava", thread_id: "t1", created_at: null }))).toBe(
      "Learned by Ava",
    );
    expect(sourceLine(row({ source_kind: "decline", agent: null, created_at: null }))).toBe("From an action you declined");
    expect(countLine(42)).toBe("42 of 500");
  });
  it("shows Waiting for you, with removals as Forget this?", () => {
    const out = page([row({ id: "w", status: "waiting" }), row({ id: "w2", status: "waiting", removes_id: "a" })]);
    expect(out).toContain("Waiting for you");
    expect(out).toContain("Remember this?");
    expect(out).toContain("Forget this?");
  });
  it("Waiting asks Keep or Don't keep for a new memory, with its group and source", () => {
    const out = page([row({ id: "w", status: "waiting", agent: "Delegate", thread_id: "t1" })]);
    expect(out).toContain("Not used until you keep them");
    expect(out).toContain(">Keep</button>");
    expect(out).toContain("Don&#x27;t keep");
    expect(out).not.toContain(">Approve</button>");
    expect(out).toContain("How you like things · Learned in a Delegate task");
    const removal = page([row({ id: "w2", status: "waiting", removes_id: "a" })]);
    expect(removal).toContain(">Approve</button>");
  });
  it("Waiting shows the fact a replacement would close", () => {
    const out = page([row({ id: "w", status: "waiting", text: "Lives in Rome", replaces_text: "Lives in Paris" })]);
    expect(out).toContain("Replaces: Lives in Paris");
  });
  it("shows history ranges, folded under the list", () => {
    const out = page([row({ status: "closed", valid_to: "2026-12-05T10:00:00Z" })]);
    expect(out).toContain("<details");
    expect(out).toContain("History");
    expect(out).toContain("from 2026-12-01 to 2026-12-05");
  });
  it("warns at 400", () => {
    expect(page([row({})], 400)).toContain(FULL_WARNING);
    expect(page([row({})], 399)).not.toContain(FULL_WARNING);
  });
  it("shows the empty state", () => {
    expect(page([], 0)).toContain("Nothing remembered yet. Tell any agent something about yourself and it will be noted here.");
  });
  it("item shows chips, source and thread link", () => {
    const out = page([row({ basis: "inferred", locked: true, thread_id: "t9", agent: "Mailer", last_used_at: "2026-12-04T09:00:00Z" })]);
    expect(out).toContain("Inferred");
    expect(out).toContain("Learned by Mailer");
    expect(out).toContain('href="/delegate/t9"');
    expect(out).toContain("Used 4 Dec");
    expect(out).toContain("Edit");
    expect(out).toContain("Delete");
  });
  it("an AI employee's memory opens its conversation, not a Delegate task", () => {
    const out = page([row({ thread_id: "t9", agent: "Ava", agent_id: "prj_ava" })]);
    expect(out).toContain('href="/agents/prj_ava"');
    expect(out).toContain("Open the conversation");
    expect(out).not.toContain("/delegate/t9");
    expect(out).not.toContain("Open the task");
    const delegate = page([row({ thread_id: "t9", agent: "Delegate", agent_id: null })]);
    expect(delegate).toContain('href="/delegate/t9"');
    expect(delegate).toContain("Open the task");
  });
  it("pin states: Pin, Unpin, or locked with no button", () => {
    const free = page([row({})]);
    expect(free).toContain("Pin");
    expect(free).not.toContain("Unpin");
    const pinned = page([row({ locked: true, pinned: true })]);
    expect(pinned).toContain("Unpin");
    const own = page([row({ locked: true, pinned: false, source_kind: "owner" })]);
    expect(own).toContain("Locked (you wrote it)");
    expect(own).not.toContain("Unpin");
    expect(own).not.toContain(">Pin<");
    expect(own).not.toMatch(/Pin\s*<\/button>/);
  });
  it("labels", () => {
    expect(appliesLabel(row({ applies_label: "Everywhere" }))).toBe("Everywhere");
  });
});

describe("private chats", () => {
  it("startThread sends private: true", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ thread_id: "t", job_id: "j" }) });
    vi.stubGlobal("fetch", fetchMock);
    await startThread("hi", true);
    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/assistant/threads");
    expect(JSON.parse(init.body)).toEqual({ message: "hi", private: true });
  });
  it("defaults to not private", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({}) });
    vi.stubGlobal("fetch", fetchMock);
    await startThread("hi");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ message: "hi", private: false });
  });
});

describe("plan 2: declines, close suggestions, badge events", () => {
  it("a decline sends the reason, capped at 300, and nothing when empty", async () => {
    const { decide, declineBody } = await import("@/lib/approvals");
    expect(declineBody("  ")).toEqual({ approve: false });
    expect(declineBody("x".repeat(400)).reason).toHaveLength(300);
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({}) });
    vi.stubGlobal("fetch", fetchMock);
    await decide("a1", declineBody("too soon"));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ approve: false, reason: "too soon" });
  });
  it("the reason field is optional, limited to 300 and hints at memory", async () => {
    const { DeclineReason } = await import("@/components/studio/approvals/approval-card");
    const props = { value: "", onChange: () => {}, onSubmit: () => {}, onCancel: () => {}, busy: false };
    const out = renderToStaticMarkup(createElement(DeclineReason, { ...props, remembers: true }));
    expect(out).toContain("Why not? (optional)");
    expect(out).toContain('maxLength="300"');
    expect(out).toContain("Zerolag can remember this for next time.");
  });
  it("a deployed agent's approval keeps the reason field but not the memory hint", async () => {
    const { DeclineReason } = await import("@/components/studio/approvals/approval-card");
    const props = { value: "", onChange: () => {}, onSubmit: () => {}, onCancel: () => {}, busy: false };
    for (const out of [
      renderToStaticMarkup(createElement(DeclineReason, props)),
      renderToStaticMarkup(createElement(DeclineReason, { ...props, remembers: false })),
    ]) {
      expect(out).toContain("Why not? (optional)");
      expect(out).not.toContain("Zerolag can remember this for next time.");
    }
  });
  it("a declined-action correction on the Memory page carries its label", () => {
    const waiting = (source_kind: string) =>
      renderToStaticMarkup(
        createElement(MemoryWaiting, {
          rows: [row({ id: "d1", status: "waiting", kind: "correction", text: "No Friday sends", source_kind })],
          onChanged: () => {},
        }),
      );
    expect(waiting("decline")).toContain("From your declined action. Remember this for next time?");
    expect(waiting("chat")).not.toContain("From your declined action.");
  });
  it("a declined-action memory card carries its label", () => {
    const out = html(msg("memory", { action: "waiting", memory_id: "m9", text: "No Friday sends", was: null, from: "decline" }));
    expect(out).toContain("From your declined action. Remember this for next time?");
    expect(out).toContain("No Friday sends");
  });
  it("a close suggestion shows both texts and approves via /approve", async () => {
    const out = renderToStaticMarkup(
      createElement(MemoryWaiting, {
        rows: [row({ id: "c1", status: "waiting", text: "Lives in Pune", closes: true, conflicts_with: "Lives in Delhi" })],
        onChanged: () => {},
      }),
    );
    expect(out).toContain("These look like they disagree. Close the older one?");
    expect(out).toContain("Lives in Pune");
    expect(out).toContain("Lives in Delhi");
    expect(out).toContain("Older");
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ id: "c1" }) });
    vi.stubGlobal("fetch", fetchMock);
    await approveMemory("c1");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/memory/c1/approve");
  });
  it("mutations fire the memory-changed event", async () => {
    const win = new EventTarget();
    vi.stubGlobal("window", win);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({}) }));
    const seen = vi.fn();
    const off = onMemoryChanged(seen);
    await rejectMemory("c1");
    expect(seen).toHaveBeenCalledTimes(1);
    notifyIfMemoryMessages([{ kind: "text" }]);
    expect(seen).toHaveBeenCalledTimes(1);
    notifyIfMemoryMessages([{ kind: "memory" }]);
    expect(seen).toHaveBeenCalledTimes(2);
    off();
    await rejectMemory("c1");
    expect(seen).toHaveBeenCalledTimes(2);
  });
});

describe("the Memory page's side column", () => {
  it("has on/off, sensitive topics, your data and what is kept elsewhere", async () => {
    const { MemorySettingsView } = await import("@/components/studio/memory/memory-settings");
    const out = renderToStaticMarkup(
      createElement(MemorySettingsView, {
        settings: { memory_enabled: true, memory_sensitive: false },
        onChanged: () => {},
        onDeleted: () => {},
      }),
    );
    expect(out).toContain("Remember things about me");
    expect(out).toContain("Include sensitive topics");
    expect(out).toContain("Export (JSON)");
    expect(out).toContain("Delete everything");
    expect(out).toContain("Kept somewhere else");
    expect(out).toContain('href="/knowledge"');
    expect(out).toContain("Learning tab");
    expect(out).toContain("Setup tab");
    expect(out).not.toContain("Never remember");
  });
});
