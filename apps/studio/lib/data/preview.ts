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
