import { afterEach, describe, expect, it, vi } from "vitest";
import { NEW_CONVERSATION_CONFIRM, newConversation } from "@/lib/employees";

afterEach(() => vi.unstubAllGlobals());

describe("new employee conversation", () => {
  it("posts to the thread/new endpoint and returns the new id", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 201, json: async () => ({ id: "t2" }) });
    vi.stubGlobal("fetch", fetchMock);
    expect(await newConversation("e1")).toBe("t2");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/employees/e1/thread/new");
    expect(fetchMock.mock.calls[0][1].method).toBe("POST");
  });
  it("is confirmed in the agreed words", () => {
    expect(NEW_CONVERSATION_CONFIRM).toBe(
      "Start a new conversation? The current one is kept for search but no longer shown here.",
    );
  });
});
