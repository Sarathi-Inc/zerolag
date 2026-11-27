export interface PrdOpenInput {
  /** the plan is waiting for approval */
  reviewing: boolean;
  /** an assistant message is still streaming */
  streaming: boolean;
  version: number;
  /** plan version the reader closed, if any */
  closedFor: number | null;
  /** opened on request (View plan) */
  viewing: boolean;
  /** an earlier version already shown to the reader, if any */
  shownVersion: number | null;
}

/**
 * Whether the PRD panel is open. The first plan waits for its intro to finish
 * streaming; once a plan has been shown, later versions swap in place even
 * while the reply streams.
 */
export function prdPanelOpen(i: PrdOpenInput): boolean {
  if (i.viewing) return true;
  if (!i.reviewing || i.closedFor === i.version) return false;
  return !i.streaming || i.shownVersion !== null;
}
