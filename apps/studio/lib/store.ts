import { useSyncExternalStore } from "react";
import { create } from "zustand";
import { createJSONStorage, persist, type StateStorage } from "zustand/middleware";
import type { Agent, AgentStatus, Deployment, ModelToken, Version } from "./data/types";

export const SESSION_KEY = "zl-studio";
export const UI_KEY = "zl-studio-ui";

export interface StudioState {
  workspaceName: string;
  /** from the sign-up form, keyed by user id; the API has no name field, so it lives client-side */
  fullNames: Record<string, string>;
  /** remembered across sessions (localStorage) */
  sidebarCollapsed: boolean;
  lastTabByAgent: Record<string, string>;
  /** agents created this session, newest first */
  agents: Agent[];
  tokens: ModelToken[];
  /** token id -> revoked_at, for sample tokens revoked this session */
  revokedTokens: Record<string, string>;
  /** status overrides applied on top of agents (e.g. Pause), by agent id */
  agentStatus: Record<string, AgentStatus>;
  /** full lists per agent once edited this session; sample data sits underneath */
  versionsBy: Record<string, Version[]>;
  deploymentsBy: Record<string, Deployment>;
}

export interface StudioActions {
  setWorkspaceName: (name: string) => void;
  setFullName: (userId: string, name: string) => void;
  clearFullNames: () => void;
  setSidebarCollapsed: (v: boolean) => void;
  setLastTab: (agentId: string, tab: string) => void;
  addAgent: (agent: Agent) => void;
  addToken: (token: ModelToken) => void;
  revokeTokenAt: (id: string, at: string) => void;
  setAgentStatusOf: (id: string, status: AgentStatus) => void;
  setVersionsOf: (agentId: string, v: Version[]) => void;
  setDeploymentOf: (agentId: string, d: Deployment) => void;
}

export const initialStudioState = (): StudioState => ({
  workspaceName: "Personal workspace",
  fullNames: {},
  sidebarCollapsed: false,
  lastTabByAgent: {},
  agents: [],
  tokens: [],
  revokedTokens: {},
  agentStatus: {},
  versionsBy: {},
  deploymentsBy: {},
});

// sessionStorage holds everything except sidebarCollapsed, which lives in
// localStorage. No-ops on the server and when storage is blocked.
const splitStorage: StateStorage = {
  getItem: () => {
    if (typeof window === "undefined") return null;
    try {
      const raw = window.sessionStorage.getItem(SESSION_KEY);
      const ui = window.localStorage.getItem(UI_KEY);
      if (!raw && !ui) return null;
      const parsed = raw ? JSON.parse(raw) : { state: {}, version: 0 };
      if (ui) parsed.state = { ...parsed.state, ...JSON.parse(ui) };
      return JSON.stringify(parsed);
    } catch {
      return null;
    }
  },
  setItem: (_name, value) => {
    if (typeof window === "undefined") return;
    try {
      const parsed = JSON.parse(value);
      const { sidebarCollapsed, ...rest } = parsed.state;
      window.sessionStorage.setItem(SESSION_KEY, JSON.stringify({ ...parsed, state: rest }));
      window.localStorage.setItem(UI_KEY, JSON.stringify({ sidebarCollapsed }));
    } catch {
      /* storage unavailable: keep working in memory */
    }
  },
  removeItem: () => {
    if (typeof window === "undefined") return;
    try {
      window.sessionStorage.removeItem(SESSION_KEY);
      window.localStorage.removeItem(UI_KEY);
    } catch {
      /* ignore */
    }
  },
};

export function createStudioStore(opts: { skipHydration?: boolean } = {}) {
  return create<StudioState & StudioActions>()(
    persist(
      (set) => ({
        ...initialStudioState(),
        setWorkspaceName: (workspaceName) => set({ workspaceName }),
        setFullName: (userId, name) => set((s) => ({ fullNames: { ...s.fullNames, [userId]: name } })),
        clearFullNames: () => set({ fullNames: {} }),
        setSidebarCollapsed: (sidebarCollapsed) => set({ sidebarCollapsed }),
        setLastTab: (agentId, tab) =>
          set((s) => ({ lastTabByAgent: { ...s.lastTabByAgent, [agentId]: tab } })),
        addAgent: (agent) => set((s) => ({ agents: [agent, ...s.agents] })),
        addToken: (token) => set((s) => ({ tokens: [token, ...s.tokens] })),
        setAgentStatusOf: (id, status) => set((s) => ({ agentStatus: { ...s.agentStatus, [id]: status } })),
        setVersionsOf: (agentId, v) => set((s) => ({ versionsBy: { ...s.versionsBy, [agentId]: v } })),
        setDeploymentOf: (agentId, d) => set((s) => ({ deploymentsBy: { ...s.deploymentsBy, [agentId]: d } })),
        revokeTokenAt: (id, at) =>
          set((s) => ({
            tokens: s.tokens.map((t) => (t.id === id ? { ...t, revoked_at: at } : t)),
            revokedTokens: { ...s.revokedTokens, [id]: at },
          })),
      }),
      {
        name: SESSION_KEY,
        storage: createJSONStorage(() => splitStorage),
        skipHydration: opts.skipHydration,
        partialize: (s) => ({
          workspaceName: s.workspaceName,
          fullNames: s.fullNames,
          sidebarCollapsed: s.sidebarCollapsed,
          lastTabByAgent: s.lastTabByAgent,
          agents: s.agents,
          tokens: s.tokens,
          revokedTokens: s.revokedTokens,
          agentStatus: s.agentStatus,
          versionsBy: s.versionsBy,
          deploymentsBy: s.deploymentsBy,
        }),
      },
    ),
  );
}

/**
 * The app-wide store. It does not read storage at import time (that would
 * cause hydration mismatches in server-rendered pages): call
 * `hydrateStudioStore()` once on the client, from a mount effect.
 */
export const useStudio = createStudioStore({ skipHydration: true });
export const hydrateStudioStore = () => useStudio.persist.rehydrate();

/** True once the session store has been restored from storage (client only). */
export function useStoreHydrated(): boolean {
  return useSyncExternalStore(
    (notify) => useStudio.persist.onFinishHydration(notify),
    () => useStudio.persist.hasHydrated(),
    () => false,
  );
}
