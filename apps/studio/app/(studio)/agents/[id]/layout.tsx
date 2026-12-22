"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { notFound, useParams, usePathname, useRouter } from "next/navigation";
import { CloudOff } from "lucide-react";
import {
  agentFromProject,
  getAgent,
  getProjectAgent,
  isCollaborator,
  isProjectId,
  loadSharedAgent,
  type Agent,
  type ProjectAgent,
  type SharedProject,
} from "@/lib/data";
import { useStoreHydrated, useStudio } from "@/lib/store";
import { AgentProvider } from "@/components/studio/agent-context";
import { AgentHeader, ProjectAgentHeader } from "@/components/studio/agent-header";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { AgentTabs, landingTab, redirectFor, tabFromPath, tabPath, tabsFor } from "@/components/studio/agent-tabs";
import { EmployeeHeader } from "@/components/studio/employee/employee-header";
import { loadEmployee, loadSharedUse, markOpened, type EmployeeSummary, type SharedUse } from "@/lib/employees";
import { SharedEmployee } from "@/components/studio/employee/shared-employee";
import { SharedAgentTry } from "@/components/studio/shared-agent-try";
import { Skeleton } from "@/components/ui/skeleton";

export default function AgentLayout({ children }: { children: ReactNode }) {
  const { id } = useParams<{ id: string }>();
  const pathname = usePathname();
  const router = useRouter();
  const hydrated = useStoreHydrated();
  const setLastTab = useStudio((s) => s.setLastTab);
  const [agent, setAgent] = useState<Agent | null | undefined>(undefined);
  const [project, setProject] = useState<ProjectAgent | null>(null);
  const [employee, setEmployee] = useState<EmployeeSummary | null>(null);
  // an AI employee shared with the person for use only: its own page, no agent workspace
  const [shared, setShared] = useState<SharedUse | null>(null);
  // a chat or io agent shared with the person for use only: its Try page, nothing else
  const [sharedAgent, setSharedAgent] = useState<SharedProject | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [redirecting, setRedirecting] = useState<string | null>(null);
  const base = `/agents/${id}`;
  const active = tabFromPath(pathname, id);

  // Opening an agent (from the list) lands on the tab used last, else Try; an AI employee
  // always opens on its chat. Old tab URLs go to their new homes.
  useEffect(() => {
    if (!hydrated) return;
    let live = true;
    // A real project (prj_…) comes from the API; other ids are the sample agents.
    type Found = { agent: Agent; project: ProjectAgent | null; employee: EmployeeSummary | null };
    type Loaded = Found | { shared: SharedUse } | { sharedAgent: SharedProject } | null;
    const load: Promise<Loaded> = isProjectId(id)
      ? loadProject(id).then(async ([p, e]) => {
          if (p) return { agent: agentFromProject(p), project: p, employee: e };
          // not the person's to open: an AI employee or a chat or io agent shared with them
          // for use, or nothing
          const use = await loadSharedUse(id);
          if (use) return { shared: use };
          const row = await loadSharedAgent(id);
          return row ? { sharedAgent: row } : null;
        })
      : getAgent(id).then((a) => (a ? { agent: a, project: null, employee: null } : null));
    load.then(
      (loaded) => {
        if (!live) return;
        if (loaded && "shared" in loaded) {
          setShared(loaded.shared);
          return;
        }
        if (loaded && "sharedAgent" in loaded) {
          setSharedAgent(loaded.sharedAgent);
          return;
        }
        setShared(null);
        setSharedAgent(null);
        const found = loaded;
        const p = found?.project;
        const e = found?.employee ?? null;
        if (p && !e && (p.draft.status === "conversing" || p.draft.status === "prd")) {
          // the plan isn't approved yet: its page is the conversation (an AI employee whose
          // change is being planned keeps its workspace: it runs on its approved plan)
          router.replace(`/agents/new/${id}`);
          return;
        }
        const a = found?.agent ?? null;
        const here = window.location.pathname;
        // a co-editor has no Runs or Deploy: a remembered or bookmarked one goes elsewhere
        const editor = p?.draft.access?.role === "editor";
        const tab = landingTab(!!e, useStudio.getState().lastTabByAgent[id], editor);
        const moved = redirectFor(here, id, !!e, editor);
        if (a && moved !== null) {
          // an employee's old tab (its new home), or a tab this kind of agent doesn't have
          setRedirecting(moved);
          router.replace(moved);
        } else if (a && here === base && tabPath(tab, !!e, editor)) {
          const to = `${base}${tabPath(tab, !!e, editor)}`;
          setRedirecting(to);
          router.replace(to);
        }
        setProject(p ?? null);
        setEmployee(e);
        setAgent(a);
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [id, hydrated, base, router, attempt]);

  // Adjusting state while rendering: the redirect has landed once the path is its target.
  if (redirecting !== null && pathname === redirecting) setRedirecting(null);
  // An old tab reached by an in-app link while this layout stays mounted: send it on too, and
  // render nothing of it (its catch-all page would say not found).
  const editor = project?.draft.access?.role === "editor";
  const movedNow = agent && redirecting === null ? redirectFor(pathname, id, !!employee, editor) : null;
  useEffect(() => {
    if (movedNow !== null) router.replace(movedNow);
  }, [movedNow, router]);
  const ready = !!agent && redirecting === null && movedNow === null;
  const refresh = useCallback(async () => {
    if (!isProjectId(id)) return setAgent(await getAgent(id));
    const [p, e] = await loadProject(id);
    setProject(p);
    setEmployee(e);
    setAgent(p ? agentFromProject(p) : null);
  }, [id]);

  // An agent's bare path only redirects to its landing tab: it isn't a tab to remember.
  const isEmployee = !!employee;
  useEffect(() => {
    if (ready && (isEmployee || active !== "overview")) setLastTab(id, active);
  }, [ready, id, active, isEmployee, setLastTab]);

  // Its results count as seen while its workspace is open (the Agents list's "New results"):
  // marked on opening and again on leaving, so a job that finished meanwhile was seen too.
  useEffect(() => {
    if (!ready) return;
    markOpened(id);
    return () => markOpened(id);
  }, [ready, id]);

  if (agent === null && !shared && !sharedAgent) notFound();

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      {shared ? (
        <SharedEmployee key={id} projectId={id} initial={shared.state === "use" ? shared.detail : null} />
      ) : sharedAgent ? (
        <SharedAgentTry key={id} project={sharedAgent} />
      ) : failed ? (
        <EmptyState
          icon={CloudOff}
          title="Can't reach Zerolag right now"
          body="Your agent is safe. Check your connection and try again."
          action={
            <Button
              onClick={() => {
                setFailed(false);
                setAttempt((n) => n + 1);
              }}
            >
              Retry
            </Button>
          }
        />
      ) : agent && ready ? (
        <AgentProvider value={{ agent, project, employee, refresh }}>
          {employee && project ? (
            <EmployeeHeader agent={agent} project={project} employee={employee} />
          ) : project ? (
            <ProjectAgentHeader agent={agent} project={project} />
          ) : (
            <AgentHeader agent={agent} />
          )}
          <div className="mt-6">
            <AgentTabs agentId={id} active={active} tabs={tabsFor(!!employee, editor)} />
          </div>
          <div className="pt-6">{children}</div>
        </AgentProvider>
      ) : (
        <div aria-busy="true" className="flex flex-col gap-4">
          <span className="sr-only">Loading agent…</span>
          <Skeleton className="h-9 w-64" />
          <Skeleton className="h-5 w-96 max-w-full" />
          <Skeleton className="mt-4 h-10 w-full" />
        </div>
      )}
    </div>
  );
}

/** The project and the AI employee behind it, if any. The owner's employee comes from their own
 *  list (read alongside the project); a collaborator's shared one is read by the project's id. */
async function loadProject(projectId: string): Promise<[ProjectAgent | null, EmployeeSummary | null]> {
  const [p, e] = await Promise.all([getProjectAgent(projectId), loadEmployee(projectId, false)]);
  if (p && !e && isCollaborator(p.draft) && p.draft.prd?.template === "employee") return [p, await loadEmployee(projectId, true)];
  return [p, e];
}
