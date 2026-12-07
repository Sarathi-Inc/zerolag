import { api, ApiError } from "../api";

// The Test tab's session with a real agent: a private preview container the server
// starts, stops and talks to. The agent's key never reaches the browser: the server
// adds it to every call (services/zerolag/zerolag/runtime/preview.py).

const path = (id: string) => `/api/projects/${encodeURIComponent(id)}/preview`;

export type PreviewStatus = "starting" | "running" | "stopped";

export interface PreviewSession {
  status: PreviewStatus;
  /** ISO time the session ends (15 minutes after it started); null when stopped */
  expiresAt: string | null;
}

/** One run as the agent replies to a message or an input (POST …/runs, …/messages). */
export interface PreviewReply {
  run_id: string;
  status: "succeeded" | "failed";
  output: string | null;
  /** the agent's own plain sentence when the run failed */
  error: string | null;
  conversation_id?: string | null;
}

/** A run's details (GET …/runs/{id}). */
export interface PreviewRun {
  id: string;
  status: "succeeded" | "failed";
  output: string | null;
  error: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  latency_ms: number | null;
}

export async function getPreview(id: string): Promise<PreviewSession> {
  return api<PreviewSession>(path(id));
}

/** Starts the session (or joins the one starting/running). Can take a while the first time. */
export async function startPreview(id: string): Promise<PreviewSession> {
  return api<PreviewSession>(path(id), { method: "POST", body: {} });
}

export async function endPreview(id: string): Promise<PreviewSession> {
  return api<PreviewSession>(path(id), { method: "DELETE", body: {} });
}

/** `io` agents: one input → one output. */
export async function runPreview(id: string, input: string): Promise<PreviewReply> {
  return api<PreviewReply>(`${path(id)}/runs`, { method: "POST", body: { input } });
}

export async function getPreviewRun(id: string, runId: string): Promise<PreviewRun> {
  return api<PreviewRun>(`${path(id)}/runs/${encodeURIComponent(runId)}`);
}

/** `chat` agents: a conversation keeps the history between messages. */
export async function startPreviewConversation(id: string): Promise<string> {
  const r = await api<{ conversation_id: string }>(`${path(id)}/conversations`, { method: "POST", body: {} });
  return r.conversation_id;
}

/** Forgets everything the agent remembers about the Test tab's user ("preview"). */
export async function clearPreviewMemory(id: string): Promise<void> {
  await api<void>(`${path(id)}/memory`, { method: "DELETE", body: {} });
}

export async function sendPreviewMessage(id: string, conversationId: string, message: string): Promise<PreviewReply> {
  return api<PreviewReply>(`${path(id)}/conversations/${encodeURIComponent(conversationId)}/messages`, {
    method: "POST",
    body: { message },
  });
}

/** The session is gone (ended, expired, or never started): the person starts again. */
/** A run's total tokens, or null when the agent didn't report them (never a made-up 0). */
export function runTokens(run: Pick<PreviewRun, "input_tokens" | "output_tokens">): number | null {
  if (run.input_tokens == null && run.output_tokens == null) return null;
  return (run.input_tokens ?? 0) + (run.output_tokens ?? 0);
}

export function isSessionGone(e: unknown): boolean {
  return (
    e instanceof ApiError &&
    e.status === 409 &&
    /test session (ended|first)/i.test(e.detail)
  );
}

/** Parsed JSON when the whole output is JSON (an object or array), else null. */
export function jsonOutput(output: string | null): unknown {
  const t = output?.trim();
  if (!t || !/^[[{]/.test(t)) return null;
  try {
    return JSON.parse(t);
  } catch {
    return null;
  }
}

// --- Long-running (task) agents: the Test tab's tasks ---------------------------------------

import type { PreviewTask, PreviewTaskItem, TaskEvent, TaskRequest } from "./types";

const tasksPath = (id: string) => `${path(id)}/tasks`;
const taskPath = (id: string, taskId: string) => `${tasksPath(id)}/${encodeURIComponent(taskId)}`;

/** Starts a task on the test agent. The server caps its time at 15 minutes. */
export async function startPreviewTask(id: string, body: TaskRequest): Promise<PreviewTask> {
  return api<PreviewTask>(tasksPath(id), { method: "POST", body });
}

export async function listPreviewTasks(id: string): Promise<{ tasks: PreviewTask[]; next_cursor: string | null }> {
  return api(tasksPath(id));
}

export async function getPreviewTask(id: string, taskId: string): Promise<PreviewTask> {
  return api<PreviewTask>(taskPath(id, taskId));
}

export async function listPreviewTaskItems(
  id: string,
  taskId: string,
  cursor?: string | null,
  limit?: number,
): Promise<{ items: PreviewTaskItem[]; next_cursor: string | null }> {
  const q = new URLSearchParams();
  if (cursor) q.set("cursor", cursor);
  if (limit) q.set("limit", String(limit));
  const qs = q.toString();
  return api(`${taskPath(id, taskId)}/items${qs ? `?${qs}` : ""}`);
}

export async function cancelPreviewTask(id: string, taskId: string): Promise<PreviewTask> {
  return api<PreviewTask>(`${taskPath(id, taskId)}/cancel`, { method: "POST", body: {} });
}

/** Stops and starts the test agent over the same data, to see a task carry on after a restart. */
export async function restartPreview(id: string): Promise<PreviewSession> {
  return api<PreviewSession>(`${path(id)}/restart`, { method: "POST", body: {} });
}

/** Reads one SSE block (lines without the blank line). Null for a comment-only block, a
 *  `marker` event, or one with no usable id or type. */
function parseBlock(block: string): TaskEvent | null {
  let seq: number | null = null;
  let type = "";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line === "" || line.startsWith(":")) continue;
    const i = line.indexOf(":");
    const field = i < 0 ? line : line.slice(0, i);
    const value = i < 0 ? "" : line.slice(i + 1).replace(/^ /, "");
    if (field === "id") seq = /^\d+$/.test(value) ? Number(value) : null;
    else if (field === "event") type = value;
    else if (field === "data") data.push(value);
  }
  if (seq === null || !type || type === "marker") return null;
  const raw = data.join("\n");
  try {
    return { seq, type, data: raw ? JSON.parse(raw) : null };
  } catch {
    return { seq, type, data: null, truncated: true };
  }
}

/**
 * Follows a task's events (Server-Sent Events over fetch). Resumes after `lastEventId`.
 * Resolves "ended" when the stream closes by itself or the caller aborts, and "dropped"
 * when the connection failed (the caller may reconnect with the last seq it saw).
 */
export async function streamPreviewTaskEvents(
  id: string,
  taskId: string,
  opts: { lastEventId?: string | null; signal?: AbortSignal; onEvent: (e: TaskEvent) => void },
): Promise<"ended" | "dropped"> {
  const headers: Record<string, string> = { Accept: "text/event-stream" };
  if (opts.lastEventId) headers["Last-Event-ID"] = opts.lastEventId;
  try {
    const res = await fetch(`${taskPath(id, taskId)}/events`, {
      credentials: "same-origin",
      headers,
      signal: opts.signal,
    });
    if (!res.ok || !res.body) return "dropped";
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    const flush = (final: boolean) => {
      buf = buf.replace(/\r\n?/g, "\n");
      let at: number;
      while ((at = buf.indexOf("\n\n")) >= 0) {
        const e = parseBlock(buf.slice(0, at));
        buf = buf.slice(at + 2);
        if (e) opts.onEvent(e);
      }
      if (final && buf.trim()) {
        const e = parseBlock(buf);
        if (e) opts.onEvent(e);
        buf = "";
      }
    };
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      // a "\r" may end a chunk with its "\n" still to come: hold it back
      if (buf.endsWith("\r")) {
        buf = buf.slice(0, -1);
        flush(false);
        buf += "\r";
      } else flush(false);
    }
    buf += decoder.decode();
    flush(true);
    return "ended";
  } catch {
    return opts.signal?.aborted ? "ended" : "dropped";
  }
}
