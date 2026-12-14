import { api } from "../api";

/** What Zerolag told the owner about an agent: a rollback, a pause, a watch's report. Title and
 *  body are Zerolag's own sentences (never run or feedback text). */
export interface Notice {
  id: string;
  kind: string;
  title: string;
  body: string;
  projectId: string | null;
  createdAt: string;
  readAt: string | null;
}

/** The account's switch that pauses every agent's self-improvement, and whether this Zerolag
 *  can email notices. */
export interface SelfImprovementSwitch {
  paused: boolean;
  emailReady: boolean;
}

/** The newest 50 notices, or only the unread ones. */
export async function listNotices(opts: { unread?: boolean } = {}): Promise<Notice[]> {
  return (await api<{ notices: Notice[] }>(opts.unread ? "/api/notices?unread=true" : "/api/notices")).notices;
}

export const markNoticeRead = (id: string) => api<{ ok: boolean }>(`/api/notices/${encodeURIComponent(id)}/read`, { method: "POST", body: {} });

export const markAllNoticesRead = () => api<{ ok: boolean }>("/api/notices/read-all", { method: "POST", body: {} });

export const getSelfImprovement = () => api<SelfImprovementSwitch>("/api/self-improvement");

export const setSelfImprovementPaused = (paused: boolean) =>
  api<SelfImprovementSwitch>("/api/self-improvement", { method: "PUT", body: { paused } });
