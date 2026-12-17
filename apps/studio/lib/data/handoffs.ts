import { api, ApiError } from "../api";

/** An agent an AI employee may hand work to. `ready`: deployed (an agent) or active (an
 *  employee). */
export interface CanAskMember {
  project_id: string;
  name: string;
  kind: "employee" | "agent";
  job: string;
  ready: boolean;
}

/** One hand-off of a task. Amounts are strings (dollars). */
export interface TraceHandoff {
  id: string;
  parent_handoff_id: string | null;
  depth: number;
  /** the asking agent's name */
  from: string;
  /** the asked agent's name */
  to: string;
  kind: "employee" | "agent";
  status: string;
  request_preview: string;
  cost_usd: string;
  /** the hand-off whose answer this one sent back */
  send_back_of: string | null;
  created_at: string;
  ended_at: string | null;
  waited_on_approval: boolean;
}

/** A task's root job and every hand-off under it. */
export interface HandoffTrace {
  root: { job_id: string; agent: string; status: string; spent_usd: string };
  handoffs: TraceHandoff[];
}

export interface TraceNode {
  handoff: TraceHandoff;
  children: TraceNode[];
}

const canAsk = (id: string) => `/api/employees/${encodeURIComponent(id)}/can-ask`;

/** `id`: the AI employee's project id. */
export const getCanAsk = (id: string) => api<{ members: CanAskMember[] }>(canAsk(id)).then((r) => r.members);

/** Replace the list; a list the API refuses throws its sentence (`ApiError.detail`). */
export const setCanAsk = (id: string, memberIds: string[]) =>
  api<{ members: CanAskMember[] }>(canAsk(id), { method: "PUT", body: { member_ids: memberIds } }).then((r) => r.members);

/** Every agent of the owner's that could be on the list. */
export const getCanAskOptions = (id: string) => api<{ members: CanAskMember[] }>(`${canAsk(id)}/options`).then((r) => r.members);

/** A task's hand-offs (any job of the chain may be given); null when there is none to show. */
export async function getTrace(jobId: string): Promise<HandoffTrace | null> {
  try {
    return await api<HandoffTrace>(`/api/handoffs/trace/${encodeURIComponent(jobId)}`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

const micro = (usd: string) => {
  const n = Math.round(Number.parseFloat(usd) * 1_000_000);
  return Number.isFinite(n) ? n : 0;
};

/** What the whole task spent: the root's own spend and every hand-off's cost, 2 decimals. */
export function traceTotal(t: HandoffTrace): string {
  const total = t.handoffs.reduce((sum, h) => sum + micro(h.cost_usd), micro(t.root.spent_usd));
  return (total / 1_000_000).toFixed(2);
}

/** The hand-offs as a tree: each under the hand-off whose job made it (by
 *  `parent_handoff_id`; the root's own at the top, as is one whose parent isn't listed), in
 *  creation order. A send-back sits beside the answer it sent back. */
export function traceTree(t: HandoffTrace): TraceNode[] {
  const ordered = t.handoffs
    .map((h, i) => ({ h, i }))
    .sort((a, b) => a.h.created_at.localeCompare(b.h.created_at) || a.i - b.i)
    .map(({ h }) => h);
  const nodes = new Map(ordered.map((h) => [h.id, { handoff: h, children: [] as TraceNode[] }]));
  const top: TraceNode[] = [];
  for (const h of ordered) {
    const node = nodes.get(h.id)!;
    const parent = h.parent_handoff_id ? nodes.get(h.parent_handoff_id) : undefined;
    (parent && parent !== node ? parent.children : top).push(node);
  }
  return top;
}
