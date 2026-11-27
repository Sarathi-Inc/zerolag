import { useSyncExternalStore } from "react";
import { create } from "zustand";
import { createJSONStorage, persist, type StateStorage } from "zustand/middleware";
import type {
  Agent, AgentStatus, BrowserSettings, Draft, KnowledgeSource, ModelToken, RetrievalSettings, Skill, Tool,
} from "./data/types";

export const SESSION_KEY = "zl-studio";
export const UI_KEY = "zl-studio-ui";

export interface StudioState {
  workspaceName: string;
  /** remembered across sessions (localStorage) */
  sidebarCollapsed: boolean;
  lastTabByAgent: Record<string, string>;
  /** agents created this session, newest first */
  agents: Agent[];
  drafts: Record<string, Draft>;
  addedSources: Record<string, KnowledgeSource[]>;
  removedSourceIds: string[];
  /** patches over sample or added sources (status flips, re-sync) */
  sourceOverrides: Record<string, Partial<KnowledgeSource>>;
  retrieval: Record<string, RetrievalSettings>;
  /** tools added this session; the secret itself is never stored, only secretSet */
  addedTools: Record<string, Tool[]>;
  toolOverrides: Record<string, Partial<Tool>>;
  addedSkills: Record<string, Skill[]>;
  skillOverrides: Record<string, Partial<Skill>>;
  browser: Record<string, BrowserSettings>;
  tokens: ModelToken[];
  /** token id -> revoked_at, for sample tokens revoked this session */
  revokedTokens: Record<string, string>;
  /** integration ids connected this session */
  connectedIntegrations: string[];
  /** status overrides applied on top of agents (e.g. Pause), by agent id */
  agentStatus: Record<string, AgentStatus>;
}

export interface StudioActions {
  setWorkspaceName: (name: string) => void;
  setSidebarCollapsed: (v: boolean) => void;
  setLastTab: (agentId: string, tab: string) => void;
  addAgent: (agent: Agent) => void;
  saveDraft: (draft: Draft) => void;
  addSourceTo: (agentId: string, source: KnowledgeSource) => void;
  removeSourceFrom: (id: string) => void;
  patchSource: (id: string, patch: Partial<KnowledgeSource>) => void;
  setRetrieval: (agentId: string, r: RetrievalSettings) => void;
  addToolTo: (agentId: string, tool: Tool) => void;
  patchTool: (id: string, patch: Partial<Tool>) => void;
  addSkillTo: (agentId: string, skill: Skill) => void;
  patchSkill: (id: string, patch: Partial<Skill>) => void;
  setBrowser: (agentId: string, b: BrowserSettings) => void;
  addToken: (token: ModelToken) => void;
  revokeTokenAt: (id: string, at: string) => void;
  connectIntegration: (id: string) => void;
  setAgentStatusOf: (id: string, status: AgentStatus) => void;
}

export const initialStudioState = (): StudioState => ({
  workspaceName: "Aankit's workspace",
  sidebarCollapsed: false,
  lastTabByAgent: {},
  agents: [],
  drafts: {},
  addedSources: {},
  removedSourceIds: [],
  sourceOverrides: {},
  retrieval: {},
  addedTools: {},
  toolOverrides: {},
  addedSkills: {},
  skillOverrides: {},
  browser: {},
  tokens: [],
  revokedTokens: {},
  connectedIntegrations: [],
  agentStatus: {},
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
        setSidebarCollapsed: (sidebarCollapsed) => set({ sidebarCollapsed }),
        setLastTab: (agentId, tab) =>
          set((s) => ({ lastTabByAgent: { ...s.lastTabByAgent, [agentId]: tab } })),
        addAgent: (agent) => set((s) => ({ agents: [agent, ...s.agents] })),
        saveDraft: (draft) => set((s) => ({ drafts: { ...s.drafts, [draft.id]: draft } })),
        addSourceTo: (agentId, source) =>
          set((s) => ({
            addedSources: { ...s.addedSources, [agentId]: [...(s.addedSources[agentId] ?? []), source] },
          })),
        removeSourceFrom: (id) => set((s) => ({ removedSourceIds: [...s.removedSourceIds, id] })),
        patchSource: (id, patch) =>
          set((s) => ({ sourceOverrides: { ...s.sourceOverrides, [id]: { ...s.sourceOverrides[id], ...patch } } })),
        setRetrieval: (agentId, r) => set((s) => ({ retrieval: { ...s.retrieval, [agentId]: r } })),
        addToolTo: (agentId, tool) =>
          set((s) => ({ addedTools: { ...s.addedTools, [agentId]: [...(s.addedTools[agentId] ?? []), tool] } })),
        patchTool: (id, patch) =>
          set((s) => ({ toolOverrides: { ...s.toolOverrides, [id]: { ...s.toolOverrides[id], ...patch } } })),
        addSkillTo: (agentId, skill) =>
          set((s) => ({ addedSkills: { ...s.addedSkills, [agentId]: [...(s.addedSkills[agentId] ?? []), skill] } })),
        patchSkill: (id, patch) =>
          set((s) => ({ skillOverrides: { ...s.skillOverrides, [id]: { ...s.skillOverrides[id], ...patch } } })),
        setBrowser: (agentId, b) => set((s) => ({ browser: { ...s.browser, [agentId]: b } })),
        addToken: (token) => set((s) => ({ tokens: [token, ...s.tokens] })),
        connectIntegration: (id) =>
          set((s) => ({ connectedIntegrations: [...new Set([...s.connectedIntegrations, id])] })),
        setAgentStatusOf: (id, status) => set((s) => ({ agentStatus: { ...s.agentStatus, [id]: status } })),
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
          sidebarCollapsed: s.sidebarCollapsed,
          lastTabByAgent: s.lastTabByAgent,
          agents: s.agents,
          drafts: s.drafts,
          addedSources: s.addedSources,
          removedSourceIds: s.removedSourceIds,
          sourceOverrides: s.sourceOverrides,
          retrieval: s.retrieval,
          addedTools: s.addedTools,
          toolOverrides: s.toolOverrides,
          addedSkills: s.addedSkills,
          skillOverrides: s.skillOverrides,
          browser: s.browser,
          tokens: s.tokens,
          revokedTokens: s.revokedTokens,
          connectedIntegrations: s.connectedIntegrations,
          agentStatus: s.agentStatus,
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
