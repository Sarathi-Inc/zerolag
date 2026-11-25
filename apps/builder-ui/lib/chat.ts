// Chat agents in the UI (ADR 0020, #251): a conversation, its messages, and the reply
// streamed as the model writes it. The stream is server-sent events, read with fetch
// (EventSource can't send the access token), through this site's /api like every call.

export interface ConversationView {
  id: string;
  agent_id: string;
  agent_version: string;
  channel: string;
  answering: string | null;
  messages: number;
  created_at: string;
  last_message_at: string | null;
  expires_at: string;
}

export interface ChatMessage {
  seq?: number;
  role: "user" | "agent";
  text: string;
  at: string;
  state?: "answered" | "pending" | "unanswered";
  run_id?: string | null;
}

export interface StreamEvent {
  event: string;
  data: Record<string, unknown>;
}

/** Complete events in `buffer`, and what's left of it (an event still arriving). */
export function parseSse(buffer: string): { events: StreamEvent[]; rest: string } {
  const events: StreamEvent[] = [];
  const blocks = buffer.replace(/\r\n/g, "\n").split("\n\n");
  const rest = blocks.pop() ?? "";
  for (const block of blocks) {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith(":")) continue; // a comment: the server's keep-alive
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
    }
    if (!data.length) continue;
    try {
      events.push({ event, data: JSON.parse(data.join("\n")) });
    } catch {
      // not ours: ignored
    }
  }
  return { events, rest };
}

/** What the page shows while an answer comes: the reply so far, and the messages. */
export interface ChatState {
  messages: ChatMessage[];
  draft: string; // the reply as it's being written
  answering: string | null; // the run answering now
}

export function onEvent(state: ChatState, { event, data }: StreamEvent): ChatState {
  switch (event) {
    case "ready":
      return { ...state, answering: (data.answering as string | null) ?? state.answering };
    case "delta":
      return { ...state, draft: state.draft + String(data.text ?? ""), answering: (data.run as string) ?? state.answering };
    case "restart": // a fallback model starts the answer again
      return { ...state, draft: "" };
    case "reply": {
      const message = data as unknown as ChatMessage;
      const known = message.seq !== undefined && state.messages.some((m) => m.seq === message.seq);
      const messages = known
        ? state.messages.map((m) => (m.seq === message.seq ? message : m))
        : [...state.messages, message];
      return { messages, draft: "", answering: null };
    }
    default:
      return state;
  }
}

/** Follow a conversation's stream until it ends (the server ends it every few
 *  minutes: open it again), passing each event on. */
export async function follow(
  conversationId: string,
  token: () => Promise<string | null>,
  each: (event: StreamEvent) => void,
  signal: AbortSignal,
  fetchImpl: typeof fetch = fetch,
  base = "/api",
): Promise<void> {
  const access = await token();
  const response = await fetchImpl(`${base}/v1/conversations/${encodeURIComponent(conversationId)}/stream`, {
    headers: { Accept: "text/event-stream", ...(access ? { Authorization: `Bearer ${access}` } : {}) },
    signal,
  });
  if (!response.ok || !response.body) throw new Error(`the stream answered ${response.status}`);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const { events, rest } = parseSse(buffer);
    buffer = rest;
    events.forEach(each);
  }
}
