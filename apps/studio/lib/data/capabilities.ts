import { api } from "@/lib/api";

export interface NotYet {
  feature: string;
  level: string;
}

export interface Capabilities {
  can_build: string;
  /** what knowledge agents can do (Level 4) */
  knowledge?: string;
  /** what AI employees can do (Level 5) */
  employees?: string;
  /** the tool agents line, e.g. "Agents that search the web, read pages, …" */
  tools: string;
  checked: string;
  use: string;
  history: string;
  /** what deployed chat agents, AI employees and the Assistant remember (Level 6) */
  memory?: string;
  /** what the improver does (Level 7) */
  learning?: string;
  /** what the self-evolving loop does (Level 8) */
  self_evolving?: string;
  /** what teams can do: a lead AI employee and its members (Level 9) */
  teams?: string;
  /** what skills are and how agents use them */
  skills?: string;
  models: string[];
  not_yet: NotYet[];
}

let cached: Promise<Capabilities> | null = null;

/** What Zerolag can build right now. Public endpoint, cached for the session; a failure is not cached. */
export function getCapabilities(): Promise<Capabilities> {
  if (!cached) {
    cached = api<Capabilities>("/api/capabilities");
    cached.catch(() => {
      cached = null;
    });
  }
  return cached;
}
