import { api } from "./api";

/** Typed client for /api/approvals and an agent's standing permissions, plus display helpers. */

export type Risk = "read" | "write" | "send" | "delete" | "pay";
export type ApprovalStatus = "pending" | "approved" | "partly_approved" | "rejected" | "expired" | "done";
export type ItemStatus = "pending" | "running" | "ok" | "error" | "skipped";

export interface ApprovalItem {
  id: string;
  position: number;
  app: string;
  action: string;
  risk: Risk;
  /** written by the agent: never trusted as the main description */
  label: string;
  selected: boolean;
  edited: boolean;
  status: ItemStatus;
  error: string | null;
  /** only in the detail view */
  args?: Record<string, unknown> | null;
  result?: unknown;
  /** if the API ever says an item can't be edited */
  editable?: boolean;
  /** a browser step's screenshot is fetched from the screenshot route */
  has_screenshot?: boolean;
  /** why this became a card rather than running on its own (e.g. the daily limit) */
  note?: string | null;
  /** detail view: the rules "always allow" may save, each as its sentence (empty: none) */
  always_allow_options?: AlwaysAllowOption[];
  /** detail view: why this can't be always allowed, when that needs saying */
  always_asks?: string | null;
}

export interface AlwaysAllowOption {
  choice: "default" | "exact" | "domain";
  sentence: string;
}

export interface Approval {
  id: string;
  agent_id: string | null;
  agent_name: string;
  /** written by the agent */
  summary: string;
  status: ApprovalStatus;
  edited: boolean;
  item_count: number;
  risk_counts: Record<string, number>;
  created_at: string | null;
  expires_at: string | null;
  decided_at: string | null;
  items: ApprovalItem[];
  /** asked for by the Assistant or an AI employee: a decline reason can be remembered */
  remembers?: boolean;
  /** "From outside · <key name>" when an outside task's employee asked */
  source?: string | null;
  /** the collaborator whose test of a shared AI employee asked for it; null for the owner's own */
  requestedByEmail?: string | null;
  /** a hand-off's chain of agent names, from the task's start to the agent that asked; null
   *  when no hand-off led here */
  chain?: string[] | null;
  /** "{token} · {person}" when the firm's own app answered it, not Zerolag (the app's words) */
  decided_via?: string | null;
  /** a card on a colleague's shared connection (null otherwise) */
  shared_connection?: SharedConnectionCard | null;
  /** whether the signed-in person answers it (false: they asked and wait for the approver) */
  can_decide?: boolean;
}

export interface SharedConnectionCard {
  app: string | null;
  label: string | null;
  owner_email: string | null;
  approver_email: string | null;
  requester_email: string | null;
}

export interface Decision {
  approve: boolean;
  selected?: string[];
  edits?: Record<string, Record<string, unknown>>;
  confirm_pay?: boolean;
  always_allow?: (string | { item_id: string; choice: AlwaysAllowOption["choice"] })[];
  /** Why the person declined (declines only, at most DECLINE_REASON_MAX characters). */
  reason?: string;
}

export const DECLINE_REASON_MAX = 300;
export const DECLINE_REASON_LABEL = "Why not? (optional)";
export const DECLINE_REASON_HINT = "Zerolag can remember this for next time.";
/** The body of a decline: the reason only when one was typed. */
export function declineBody(reason: string): Decision {
  const r = reason.trim().slice(0, DECLINE_REASON_MAX);
  return r ? { approve: false, reason: r } : { approve: false };
}

export interface Permission {
  /** the rule's id (revoke by it) */
  id: string;
  app: string;
  action: string;
  created_at: string | null;
  /** the rule as one sentence, e.g. "Inserts into leads" or "Emails to anyone at acme.com" */
  sentence?: string;
  /** how many actions it let run in the last 7 days */
  runs_7d?: number;
  /** an older rule that covers every recipient of a send */
  broad?: boolean;
  /** set by the API when the action alone isn't readable (a saved login: its name, not its id) */
  label?: string | null;
}

const B = "/api/approvals";

export const listApprovals = (status: "pending" | "all") =>
  api<{ approvals: Approval[] }>(`${B}?status=${status}`).then((r) => r.approvals);
export const pendingCount = () => api<{ pending: number }>(`${B}/count`).then((r) => r.pending);
export const getApproval = (id: string) => api<Approval>(`${B}/${id}`);
export const decide = (id: string, body: Decision) =>
  api<Approval>(`${B}/${id}/decision`, { method: "POST", body });
export const listPermissions = (agentId: string) =>
  api<{ permissions: Permission[] }>(`/api/agents/${agentId}/permissions`).then((r) => r.permissions);
/** Every agent's "always allow", Delegate's included, in one list (revoking stays per agent). */
export const listAllPermissions = () =>
  api<{ permissions: AgentPermission[] }>("/api/permissions").then(
    (r) => r.permissions,
  );
export type AgentPermission = Permission & { agent_id: string; agent_name: string | null };
export interface PermissionGroup {
  agent_id: string;
  agent_name: string;
  permissions: AgentPermission[];
}
/** The list from `listAllPermissions`, one group per agent, in the API's order. */
export function groupByAgent(perms: AgentPermission[]): PermissionGroup[] {
  const groups: PermissionGroup[] = [];
  for (const p of perms) {
    let g = groups.find((x) => x.agent_id === p.agent_id);
    if (!g) {
      g = { agent_id: p.agent_id, agent_name: p.agent_name || "Untitled agent", permissions: [] };
      groups.push(g);
    }
    g.permissions.push(p);
  }
  return groups;
}
export const revokePermission = (agentId: string, ruleId: string) =>
  api<void>(`/api/agents/${agentId}/permissions/${encodeURIComponent(ruleId)}`, { method: "DELETE" });
/** How many app actions an agent may run without asking in 24 hours (0 to 2,000). */
export const getAutoLimit = (agentId: string) =>
  api<{ limit: number }>(`/api/agents/${agentId}/auto-limit`).then((r) => r.limit);
export const setAutoLimit = (agentId: string, limit: number) =>
  api<{ limit: number }>(`/api/agents/${agentId}/auto-limit`, { method: "PUT", body: { limit } }).then(
    (r) => r.limit,
  );
export const AUTO_LIMIT_MAX = 2000;
export const AUTO_LIMIT_LABEL = "Automatic actions per day";
export const BROAD_HINT = "Remove and re-allow to narrow it.";
/** "Ran once this week", "Ran 4 times this week", or nothing. */
export function runsText(n: number | undefined): string {
  if (!n) return "";
  return n === 1 ? "Ran once this week" : `Ran ${n} times this week`;
}

export const EMPTY_PENDING = "Nothing is waiting for you.";
export const EMPTY_PERMISSIONS = "Nothing is always allowed.";
export const EXPIRED_TEXT = "This approval expired.";
export const POLL_EVERY_MS = 2000;
export const POLL_MAX_MS = 120_000;

// --- display ---------------------------------------------------------------------------------

export const RISK_LABEL: Record<string, string> = {
  read: "Read",
  write: "Write",
  send: "Send",
  delete: "Delete",
  pay: "Payment",
};
export const riskLabel = (risk: string) => RISK_LABEL[risk] ?? "Action";

/** A write to the employee's knowledge base: the app is Zerolag's own, not a connected one. */
export const KNOWLEDGE_APP = "knowledge";
export const isKnowledgeItem = (item: Partial<Pick<ApprovalItem, "app">>) => item.app === KNOWLEDGE_APP;

/** "Gmail" from "gmail", "Google Calendar" from "google_calendar". */
export function appName(slug: string): string {
  if (slug === KNOWLEDGE_APP) return "Knowledge base";
  return slug
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");
}

/** "send_email" → "Send email". */
export function actionName(action: string): string {
  const words = action.replace(/[_\-.]+/g, " ").trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export interface PreviewRow {
  key: string;
  label: string;
  value: string;
  /** a string field the person may edit */
  editable: boolean;
  long?: boolean;
}

function show(v: unknown): string {
  if (v == null) return "";
  if (typeof v === "string") return v;
  if (Array.isArray(v) && v.every((x) => typeof x === "string")) return v.join(", ");
  return JSON.stringify(v);
}

const first = (args: Record<string, unknown>, keys: string[]) => keys.find((k) => k in args);

/** The readable preview of an item's args: email as To/Subject/Body, custom HTTP as method + path,
 * anything else as key and value rows. Only string fields are editable. */
export function previewRows(args: Record<string, unknown> | null | undefined): PreviewRow[] {
  if (!args) return [];
  const row = (key: string, label: string, long = false): PreviewRow => ({
    key,
    label,
    value: show(args[key]),
    editable: typeof args[key] === "string",
    long,
  });
  // Every argument is shown: a hidden one (a bcc, a request body) could carry what the person
  // never saw. The familiar ones come first.
  const rest = (shown: string[]) =>
    Object.keys(args)
      .filter((k) => !shown.includes(k))
      .map((k) => row(k, actionName(k), show(args[k]).length > 80));
  const to = first(args, ["to", "recipient_email", "recipient", "recipients"]);
  if (to && ("subject" in args || "body" in args)) {
    const rows = [row(to, "To")];
    if ("subject" in args) rows.push(row("subject", "Subject"));
    if ("body" in args) rows.push(row("body", "Body", true));
    return [...rows, ...rest([to, "subject", "body"])];
  }
  if (typeof args.method === "string" && typeof args.path === "string") {
    return [row("method", "Method"), row("path", "Path"), ...rest(["method", "path"])];
  }
  return rest([]);
}

/** Applies edited strings over the original args (the API takes the whole args per item). */
export function applyEdits(
  args: Record<string, unknown>,
  edits: Record<string, string>,
): Record<string, unknown> {
  const out = { ...args };
  for (const [k, v] of Object.entries(edits)) if (typeof args[k] === "string") out[k] = v;
  return out;
}

/** A browser step is the exact click the person sees: never editable, never always-allowed.
 * Knowledge-base writes are the same: the server refuses edits and "always allow" for them. */
export const isBrowserItem = (item: Partial<Pick<ApprovalItem, "app">>) => item.app === "browser";
/** An agent asking to use one of your saved logins (approving it lets the agent use it). */
export const isLoginRequest = (item: Partial<Pick<ApprovalItem, "app" | "action">>) =>
  item.app === "browser" && item.action === "use_login";
/** The item's heading: app and action, or what a browser item asks. */
export function itemTitle(item: Pick<ApprovalItem, "app" | "action">): string {
  if (isLoginRequest(item)) return "Browser · Use a website login";
  if (isBrowserItem(item)) return "Browser · Commit a step";
  if (isKnowledgeItem(item)) return "Knowledge base · Add to it";
  return `${appName(item.app)} · ${actionName(item.action)}`;
}
/** A standing permission as a sentence: the API's label when it gives one. */
export const permissionText = (p: Permission) =>
  p.sentence || p.label || `${appName(p.app)} · ${actionName(p.action)}`;
export const screenshotUrl = (approvalId: string, itemId: string) =>
  `${B}/${approvalId}/items/${itemId}/screenshot`;

export const isEditable = (item: ApprovalItem) =>
  item.editable !== false && item.risk !== "read" && !isBrowserItem(item) && !isKnowledgeItem(item);

/** Always-allow is offered when the API gives the item's rule options (an agent's write or
 *  send that a rule can describe; never a developer token's). */
export const canAlwaysAllow = (
  approval: Pick<Approval, "agent_id" | "shared_connection">,
  item: Pick<ApprovalItem, "always_allow_options">,
) => approval.agent_id != null && !approval.shared_connection && (item.always_allow_options?.length ?? 0) > 0;

/** The option preselected when there are two: the exact recipients (the narrower rule). */
export const defaultChoice = (options: AlwaysAllowOption[]): AlwaysAllowOption["choice"] =>
  (options.find((o) => o.choice === "exact") ?? options[0]).choice;

/** The decision's `always_allow`: each ticked item with the option picked for it. */
export function alwaysAllowBody(
  chosen: string[],
  always: Record<string, boolean>,
  choices: Record<string, AlwaysAllowOption["choice"]>,
): { item_id: string; choice: AlwaysAllowOption["choice"] }[] {
  return chosen.filter((i) => always[i]).map((i) => ({ item_id: i, choice: choices[i] ?? "default" }));
}

export const selectionCount = (selected: Record<string, boolean>) =>
  Object.values(selected).filter(Boolean).length;

export const approveLabel = (n: number) => `Approve (${n})`;

/** The pay two-step: a payment among the chosen items makes the first click ask for confirmation. */
export function needsPayConfirm(items: ApprovalItem[], selected: Record<string, boolean>): boolean {
  return items.some((i) => i.risk === "pay" && selected[i.id]);
}

export type ApproveStep = "approve" | "confirm";
export function approveButton(
  items: ApprovalItem[],
  selected: Record<string, boolean>,
  confirming: boolean,
): { label: string; step: ApproveStep } {
  if (needsPayConfirm(items, selected) && confirming) return { label: "Confirm payment", step: "confirm" };
  return { label: approveLabel(selectionCount(selected)), step: "approve" };
}

/** An approval is read-only once it has expired (or is no longer pending). */
export const isOpen = (a: Pick<Approval, "status">) => a.status === "pending";
export const isExpired = (a: Pick<Approval, "status">) => a.status === "expired";

/** True while an approved approval still has items to run. */
export const isRunning = (a: Approval) =>
  (a.status === "approved" || a.status === "partly_approved") &&
  a.items.some((i) => i.selected && (i.status === "pending" || i.status === "running"));

/** Who asked, when a collaborator's test asked for it. */
export const askedWhile = (email: string) => `Asked while ${email} was testing`;

/** Who asked whom on the way to this approval; null without a hand-off chain of two or more. */
export const chainLine = (chain: string[] | null | undefined) =>
  chain && chain.length >= 2 ? `Asked by ${chain.join(" → ")}` : null;
/** The agent's own words, always shown after this so nobody mistakes them for fact. */
export const agentSays = (text: string) => `The agent says: ${text}`;
export const secondaryText = (a: Pick<Approval, "summary">, item?: Pick<ApprovalItem, "label">): string[] =>
  [a.summary, item?.label].filter((t): t is string => !!t && t.trim() !== "").map(agentSays);

export function itemResult(item: ApprovalItem): { ok: boolean; text: string } | null {
  if (item.status === "ok") return { ok: true, text: "Done." };
  if (item.status === "error") return { ok: false, text: item.error || "This didn't work." };
  if (item.status === "skipped") return { ok: false, text: "Not approved." };
  return null;
}

/** "Approved in {app · person}" or "Declined in …" for an approval answered in an app; null
 *  when it was answered here. */
export function decidedViaLine(a: Pick<Approval, "status" | "decided_via">): string | null {
  if (!a.decided_via) return null;
  return `${a.status === "rejected" ? "Declined" : "Approved"} in ${a.decided_via}`;
}

export const STATUS_WORDS: Record<ApprovalStatus, string> = {
  pending: "Waiting",
  approved: "Approved",
  partly_approved: "Partly approved",
  rejected: "Rejected",
  expired: "Expired",
  done: "Done",
};

/** "in 3 hours" / "expired" for an expiry time. */
export function expiresIn(iso: string | null, now = Date.now()): string {
  if (!iso) return "";
  const ms = new Date(iso).getTime() - now;
  if (ms <= 0) return "Expired";
  const m = Math.round(ms / 60000);
  if (m < 60) return `Expires in ${Math.max(m, 1)} min`;
  const h = Math.round(m / 60);
  if (h < 48) return `Expires in ${h} h`;
  return `Expires in ${Math.round(h / 24)} days`;
}

/** The approval a tool result is waiting on, if it is an approval_required result. Accepts the
 * result object or its JSON text. */
export function approvalIdFromResult(result: unknown): string | null {
  let r = result;
  if (typeof r === "string") {
    try {
      r = JSON.parse(r);
    } catch {
      return null;
    }
  }
  if (r && typeof r === "object") {
    const o = r as Record<string, unknown>;
    if (o.status === "approval_required" && typeof o.approval_id === "string") return o.approval_id;
    if (o.result) return approvalIdFromResult(o.result);
  }
  return null;
}

/** The line on a card using a colleague's shared connection: the approver sees who asked and
 *  whose app it is; the person who asked sees who they wait for. Null on any other card. */
export function sharedCardLine(a: Pick<Approval, "shared_connection" | "can_decide">): string | null {
  const c = a.shared_connection;
  if (!c) return null;
  if (a.can_decide === false) return `Waiting for ${c.approver_email ?? "the approver"} to approve.`;
  const app = appName(c.app ?? c.label ?? "app");
  const whose = c.owner_email && c.owner_email !== c.approver_email ? `${c.owner_email}'s` : "your";
  return `${c.requester_email ?? "Someone"} asked, using ${whose} ${app}.`;
}
