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
import { FULL_WARNING, kindLabel, appliesLabel, type MemoryRow } from "@/lib/memory";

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
  agent: "Assistant",
  thread_id: null,
  removes_id: null,
  replaces_text: null,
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
  it("groups by kind and hides Waiting when empty", () => {
    const out = page([row({ id: "a" }), row({ id: "b", kind: "person", text: "Sam is my manager" })]);
    expect(out).toContain("What Zerolag remembers");
    expect(out).toContain(kindLabel("preference"));
    expect(out).toContain(kindLabel("person"));
    expect(out).not.toContain("Waiting for you");
  });
  it("shows Waiting for you, with removals as Forget this?", () => {
    const out = page([row({ id: "w", status: "waiting" }), row({ id: "w2", status: "waiting", removes_id: "a" })]);
    expect(out).toContain("Waiting for you");
    expect(out).toContain("Remember this?");
    expect(out).toContain("Forget this?");
  });
  it("Waiting shows the fact a replacement would close", () => {
    const out = page([row({ id: "w", status: "waiting", text: "Lives in Rome", replaces_text: "Lives in Paris" })]);
    expect(out).toContain("Replaces: Lives in Paris");
  });
  it("shows history ranges", () => {
    const out = page([row({ status: "closed", valid_to: "2026-12-05T10:00:00Z" })]);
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
    expect(out).toContain('href="/assistant/t9"');
    expect(out).toContain("Used 2026-12-04");
    expect(out).toContain("Edit");
    expect(out).toContain("Delete");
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
