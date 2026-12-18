import { api } from "./api";
import { refreshConnection } from "./connections";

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
  /** a connection request's ask (`call` is CONNECTION_CALL): a catalogue app's slug, or the
   *  owner's own app's kind, label and address. Words an AI tool sent: never a key. */
  connection?: ConnectionAsk | null;
  /** a use-token request's terms (`call` is request_use_token); `name` is the AI tool's text */
  use_token?: UseTokenTerms | null;
}

export interface UseTokenTerms {
  name: string | null;
  daily_cap_usd: string | null;
  expires_in_days: number | null;
  approve: boolean;
}

export interface ConnectionAsk {
  app?: string;
  kind?: "http" | "mcp";
  label?: string;
  address?: string;
}

/** The one kind of request the owner completes with a connection they make. */
export const CONNECTION_CALL = "request_connection";
export const isConnectionRequest = (r: Pick<TokenRequest, "call">) => r.call === CONNECTION_CALL;
export const connectionRequestHref = (id: string) => `/connections?request=${encodeURIComponent(id)}`;

const REQUEST_ID = /^trq_[A-Za-z0-9_-]{1,100}$/;
/** `?request=` from the address, only when it is a plain request id. */
export function requestParam(params: { get(name: string): string | null }): string | null {
  const id = params.get("request");
  return id && REQUEST_ID.test(id) ? id : null;
}

const B = "/api/token-requests";

export const listTokenRequests = (status: "pending" | "open" | "all") =>
  api<{ requests: TokenRequest[] }>(`${B}?status=${status}`).then((r) => r.requests);
/** Pending and approving ones (`status=pending` leaves out those being approved). */
export const listOpenTokenRequests = () => listTokenRequests("open");
export const getTokenRequest = (id: string) => api<TokenRequest>(`${B}/${encodeURIComponent(id)}`);
/** A connection request is approved only with the connection that completes it. */
export const decideTokenRequest = (id: string, approve: boolean, connectionId?: string) =>
  api<TokenRequest>(`${B}/${encodeURIComponent(id)}/decision`, {
    method: "POST",
    body: connectionId ? { approve, connection_id: connectionId } : { approve },
  });

/** Completes a connection request with a connection the owner just made, once the app says it
 *  is ready; null while it isn't (nothing is sent). */
export async function answerWithConnection(requestId: string, connectionId: string): Promise<TokenRequest | null> {
  const c = await refreshConnection(connectionId);
  if (c.status !== "active") return null;
  return decideTokenRequest(requestId, true, connectionId);
}

// The app's sign-in leaves Zerolag and comes back to /connections?connected=…: which request
// that sign-in was for, and the connection it made, wait in this tab's session storage.
const CONNECT_KEY = "zl-connect-request";

export function rememberConnect(requestId: string, connectionId: string): void {
  try {
    sessionStorage.setItem(CONNECT_KEY, JSON.stringify({ request: requestId, connection: connectionId }));
  } catch {
    // no storage: the person answers from the request again
  }
}
/** The connection a sign-in started for this request made, if any. */
export function pendingConnect(requestId: string): string | null {
  try {
    const v = JSON.parse(sessionStorage.getItem(CONNECT_KEY) ?? "null") as { request?: unknown; connection?: unknown } | null;
    return v && v.request === requestId && typeof v.connection === "string" ? v.connection : null;
  } catch {
    return null;
  }
}
/** The request a sign-in was started for, to go back to it on return. */
export function pendingConnectRequest(): string | null {
  try {
    const v = JSON.parse(sessionStorage.getItem(CONNECT_KEY) ?? "null") as { request?: unknown } | null;
    return v && typeof v.request === "string" && REQUEST_ID.test(v.request) ? v.request : null;
  } catch {
    return null;
  }
}
export function forgetConnect(): void {
  try {
    sessionStorage.removeItem(CONNECT_KEY);
  } catch {
    // nothing to forget
  }
}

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
