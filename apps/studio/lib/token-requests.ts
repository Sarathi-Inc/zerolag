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
  /** the personal token's name */
  token: string | null;
  /** the thing it would change moved on since it asked */
  stale: boolean;
  /** the fields a plan would change, when the call says */
  changes: string[] | null;
}

const B = "/api/token-requests";

export const listTokenRequests = (status: "pending" | "all") =>
  api<{ requests: TokenRequest[] }>(`${B}?status=${status}`).then((r) => r.requests);
/** `status=pending` leaves out requests being approved, so ask for all and keep the open ones. */
export const listOpenTokenRequests = () => listTokenRequests("all").then((l) => l.filter(isOpenRequest));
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
