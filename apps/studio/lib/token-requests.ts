import { api } from "./api";

/** Typed client for /api/token-requests: confirmations your AI tools' tokens asked for. */

export type TokenRequestStatus = "pending" | "approving" | "approved" | "declined" | "expired" | "stale" | "failed";

export interface TokenRequest {
  id: string;
  call: string;
  agent: { id: string | null; name: string | null };
  /** what the call would do, in a sentence */
  summary: string;
  status: TokenRequestStatus;
  created_at: string | null;
  decided_at: string | null;
  result: unknown;
  /** a plain sentence when the approved call failed */
  error: string | null;
  /** the personal token's name (the decision's answer leaves it out) */
  token?: string | null;
  /** the thing it would change moved on since it asked (not in a decision's answer) */
  stale?: boolean;
  /** the fields a plan would change, when the call says (not in a decision's answer) */
  changes?: string[] | null;
}

const B = "/api/token-requests";

export const listTokenRequests = (status: "pending" | "open" | "all") =>
  api<{ requests: TokenRequest[] }>(`${B}?status=${status}`).then((r) => r.requests);
/** Pending and approving ones (`status=pending` leaves out those being approved). */
export const listOpenTokenRequests = () => listTokenRequests("open");
export const decideTokenRequest = (id: string, approve: boolean) =>
  api<TokenRequest>(`${B}/${encodeURIComponent(id)}/decision`, { method: "POST", body: { approve } });

export const isOpenRequest = (r: Pick<TokenRequest, "status">) => r.status === "pending" || r.status === "approving";

export const REQUEST_STATUS_WORDS: Record<TokenRequestStatus, string> = {
  pending: "Waiting",
  approving: "Approving…",
  approved: "Approved",
  declined: "Declined",
  expired: "Expired",
  stale: "Out of date",
  failed: "Didn't work",
};

/** How long to wait before asking again: 3 s while something is open, 30 s when nothing is. */
export const POLL_BUSY_MS = 3000;
export const POLL_IDLE_MS = 30_000;
export const pollDelay = (openCount: number) => (openCount > 0 ? POLL_BUSY_MS : POLL_IDLE_MS);

/** Asks for the open requests one at a time: the next ask is scheduled only after the last
 *  finished (one chain: a `wake()` while an ask is on its way asks again right after it, never
 *  alongside), a hidden page doesn't ask, and an answer that started before `bump()` is dropped
 *  (so a card just decided can't come back). */
export function createPoller(o: {
  load: () => Promise<TokenRequest[]>;
  onList: (l: TokenRequest[]) => void;
  isHidden: () => boolean;
  schedule?: (fn: () => void, ms: number) => unknown;
  cancel?: (t: unknown) => void;
}) {
  const schedule = o.schedule ?? ((fn, ms) => setTimeout(fn, ms));
  const cancel = o.cancel ?? ((t) => clearTimeout(t as ReturnType<typeof setTimeout>));
  let gen = 0;
  let stopped = false;
  let timer: unknown = null;
  let count = 0;
  let inflight = false;
  let wakeAfter = false;
  const next = () => {
    if (stopped) return;
    if (wakeAfter) {
      wakeAfter = false;
      void tick();
      return;
    }
    timer = schedule(tick, pollDelay(count));
  };
  const tick = async () => {
    timer = null;
    if (stopped) return;
    if (o.isHidden()) return next();
    const mine = gen;
    inflight = true;
    try {
      const l = await o.load();
      if (!stopped && mine === gen) {
        count = l.length;
        o.onList(l);
      }
    } catch {
      // keep what is shown; try again later
    } finally {
      inflight = false;
    }
    next();
  };
  return {
    start: () => void tick(),
    /** Asks now (a page that became visible); while an ask is on its way, right after it. */
    wake: () => {
      if (stopped || o.isHidden()) return;
      if (inflight) {
        wakeAfter = true;
        return;
      }
      if (timer != null) cancel(timer);
      void tick();
    },
    /** Drops answers still on their way. */
    bump: () => {
      gen += 1;
    },
    stop: () => {
      stopped = true;
      if (timer != null) cancel(timer);
    },
  };
}
