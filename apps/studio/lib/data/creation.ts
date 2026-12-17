import { api } from "../api";
import type { Build, Draft, ModelTierName, TeamBuild } from "./types";

// The creation conversation is server-owned: every call is a Zerolag API call
// (/api/projects…). A builder turn runs inside the request, so `advanceDraft`
// resolves once the builder has replied.

const path = (id: string) => `/api/projects/${encodeURIComponent(id)}`;

/** Creates a project. With a prompt the server also runs the first builder turn before replying. */
export async function createDraft(prompt: string): Promise<Draft> {
  const text = prompt.trim();
  return api<Draft>("/api/projects", { method: "POST", body: text ? { prompt: text } : {} });
}

/** The project. ApiError 404 when it doesn't exist or belongs to someone else. */
export async function getDraft(id: string): Promise<Draft> {
  return api<Draft>(path(id));
}

/**
 * Sends the person's message: a first description, an answer (the option's
 * label), "Skip", or in the "prd" state a change request (the server writes the
 * next plan version). 409 while a turn runs or once approved.
 */
export async function advanceDraft(id: string, reply: string): Promise<Draft> {
  return api<Draft>(`${path(id)}/messages`, { method: "POST", body: { text: reply } });
}

/** The reply that skips an open question. */
export const SKIP_REPLY = "Skip";

/** Approves the latest plan; `tierOverride` switches the model size (a new, approved version). */
export async function approvePrd(id: string, tierOverride?: ModelTierName): Promise<Draft> {
  return api<Draft>(`${path(id)}/approve`, {
    method: "POST",
    body: tierOverride ? { modelTier: tierOverride } : {},
  });
}

/** The latest build's live progress. ApiError 404 before there is one. */
export async function getBuild(id: string): Promise<Build> {
  return api<Build>(`${path(id)}/build`);
}

/** A team lead's latest team build (owner only). ApiError 404 when it has none. */
export async function getTeamBuild(id: string): Promise<TeamBuild> {
  return api<TeamBuild>(`${path(id)}/team-build`);
}

/** Try again on a failed team build: resumes at the first unfinished member. 409 when there
 *  is nothing to retry or it is already building. */
export async function retryTeamBuild(id: string): Promise<TeamBuild> {
  return api<TeamBuild>(`${path(id)}/team-build/retry`, { method: "POST", body: {} });
}

/** Try again: builds the approved plan again. 409 while a build runs or before approval. */
export async function rebuild(id: string): Promise<Draft> {
  return api<Draft>(`${path(id)}/rebuild`, { method: "POST", body: {} });
}

// A description typed on Home is sent from the conversation page, so the
// person sees their message and the builder thinking instead of waiting on Home.
// It is also kept in sessionStorage, so a reload in the same tab still sends it.
const queued = new Map<string, string>();
const queueKey = (id: string) => `zl-queued:${id}`;

function session(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

export function queueFirstMessage(id: string, text: string) {
  queued.set(id, text);
  try {
    session()?.setItem(queueKey(id), text);
  } catch {
    /* storage unavailable: memory only */
  }
}

/** The queued first message for a project, once. */
export function takeQueuedMessage(id: string): string | null {
  let text = queued.get(id) ?? null;
  queued.delete(id);
  try {
    const store = session();
    text ??= store?.getItem(queueKey(id)) ?? null;
    store?.removeItem(queueKey(id));
  } catch {
    /* storage unavailable */
  }
  return text;
}

/**
 * Starts a conversation from a description: an empty project now (fast), the
 * description sent from its conversation page. Resolves to the project id.
 */
export async function startDraft(text: string): Promise<string> {
  const draft = await createDraft("");
  if (text.trim()) queueFirstMessage(draft.id, text.trim());
  return draft.id;
}

/** Re-renders the latest build's prompt and tests on the current template. The draft comes
 *  back building (with a plain `warning` when something was left as it was). */
export async function rebuildOnLatestTemplate(id: string): Promise<Draft & { warning?: string }> {
  return api(`${path(id)}/rebuild-template`, { method: "POST", body: {} });
}
