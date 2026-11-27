import { useSyncExternalStore } from "react";
import { create } from "zustand";
import { createJSONStorage, persist, type StateStorage } from "zustand/middleware";
import type {
  Agent, AgentStatus, BrowserSettings, Deployment, Draft, KnowledgeSource, MemoryEntry, MemoryPolicy, ModelToken,
  RetrievalSettings, Schedule, Skill, Tool, Version,
} from "./data/types";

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
  /** full lists per agent once edited this session; sample data sits underneath */
  versionsBy: Record<string, Version[]>;
  memoryBy: Record<string, MemoryEntry[]>;
  memoryPolicyBy: Record<string, MemoryPolicy>;
  schedulesBy: Record<string, Schedule[]>;
  deploymentsBy: Record<string, Deployment>;
}

export interface StudioActions {
  setWorkspaceName: (name: string) => void;
  setFullName: (userId: string, name: string) => void;
  clearFullNames: () => void;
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
  setVersionsOf: (agentId: string, v: Version[]) => void;
  setMemoryOf: (agentId: string, m: MemoryEntry[]) => void;
  setMemoryPolicyOf: (agentId: string, p: MemoryPolicy) => void;
  setSchedulesOf: (agentId: string, s: Schedule[]) => void;
  setDeploymentOf: (agentId: string, d: Deployment) => void;
}

export const initialStudioState = (): StudioState => ({
  workspaceName: "Aankit's workspace",
  fullNames: {},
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
  versionsBy: {},
  memoryBy: {},
  memoryPolicyBy: {},
  schedulesBy: {},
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
        setVersionsOf: (agentId, v) => set((s) => ({ versionsBy: { ...s.versionsBy, [agentId]: v } })),
        setMemoryOf: (agentId, m) => set((s) => ({ memoryBy: { ...s.memoryBy, [agentId]: m } })),
        setMemoryPolicyOf: (agentId, p) => set((s) => ({ memoryPolicyBy: { ...s.memoryPolicyBy, [agentId]: p } })),
        setSchedulesOf: (agentId, v) => set((s) => ({ schedulesBy: { ...s.schedulesBy, [agentId]: v } })),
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
          versionsBy: s.versionsBy,
          memoryBy: s.memoryBy,
          memoryPolicyBy: s.memoryPolicyBy,
          schedulesBy: s.schedulesBy,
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
