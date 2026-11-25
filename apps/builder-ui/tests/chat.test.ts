import { describe, expect, it } from "vitest";
import { follow, onEvent, parseSse, type ChatState, type StreamEvent } from "../lib/chat";

const empty: ChatState = { messages: [], draft: "", answering: null };

describe("the reply stream", () => {
  it("reads events as they arrive, keeping a half-arrived one for later", () => {
    const { events, rest } = parseSse(
      'event: ready\ndata: {"answering": null}\n\n: ping\n\nevent: delta\ndata: {"text": "Hel"}\n\nevent: del',
    );
    expect(events).toEqual([
      { event: "ready", data: { answering: null } },
      { event: "delta", data: { text: "Hel" } },
    ]);
    expect(rest).toBe("event: del");
  });

  it("grows the reply as it's written, starts again on a fallback, and keeps the stored one", () => {
    const events: StreamEvent[] = [
      { event: "delta", data: { run: "r1", text: "Your " } },
      { event: "delta", data: { run: "r1", text: "order" } },
      { event: "restart", data: { run: "r1" } },
      { event: "delta", data: { run: "r1", text: "It's " } },
    ];
    const writing = events.reduce(onEvent, empty);
    expect(writing).toMatchObject({ draft: "It's ", answering: "r1" });
    const done = onEvent(writing, {
      event: "reply",
      data: { seq: 2, role: "agent", text: "It's on its way.", at: "t" },
    });
    expect(done).toEqual({
      messages: [{ seq: 2, role: "agent", text: "It's on its way.", at: "t" }],
      draft: "",
      answering: null,
    });
  });

  it("an unanswered message replaces the one shown, it doesn't repeat it", () => {
    const state: ChatState = { messages: [{ seq: 1, role: "user", text: "Hi", at: "t", state: "pending" }], draft: "", answering: "r1" };
    const after = onEvent(state, { event: "reply", data: { seq: 1, role: "user", text: "Hi", at: "t", state: "unanswered" } });
    expect(after.messages).toEqual([{ seq: 1, role: "user", text: "Hi", at: "t", state: "unanswered" }]);
  });

  it("follows the stream with the access token, through the site's /api", async () => {
    const chunks = ['event: delta\ndata: {"te', 'xt": "Hi"}\n\n'];
    let asked: { url: string; auth: string | null } | null = null;
    const fakeFetch = (async (url: string, init: RequestInit) => {
      asked = { url, auth: new Headers(init.headers).get("Authorization") };
      const body = new ReadableStream({
        start(controller) {
          for (const c of chunks) controller.enqueue(new TextEncoder().encode(c));
          controller.close();
        },
      });
      return new Response(body, { status: 200 });
    }) as unknown as typeof fetch;
    const seen: StreamEvent[] = [];
    await follow("cnv_1", async () => "tok", (e) => seen.push(e), new AbortController().signal, fakeFetch);
    expect(asked).toEqual({ url: "/api/v1/conversations/cnv_1/stream", auth: "Bearer tok" });
    expect(seen).toEqual([{ event: "delta", data: { text: "Hi" } }]);
  });
});
