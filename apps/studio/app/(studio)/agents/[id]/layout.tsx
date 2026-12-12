"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { notFound, useParams, usePathname, useRouter } from "next/navigation";
import { CloudOff } from "lucide-react";
import { agentFromProject, getAgent, getProjectAgent, isProjectId, type Agent, type ProjectAgent } from "@/lib/data";
import { useStoreHydrated, useStudio } from "@/lib/store";
import { AgentProvider } from "@/components/studio/agent-context";
import { AgentHeader, ProjectAgentHeader } from "@/components/studio/agent-header";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { AgentTabs, landingTab, tabFromPath, tabPath, tabsFor } from "@/components/studio/agent-tabs";
import { EmployeeHeader } from "@/components/studio/employee/employee-header";
import { employeeFor, listEmployees, markOpened, type EmployeeSummary } from "@/lib/employees";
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
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [redirecting, setRedirecting] = useState<string | null>(null);
  const base = `/agents/${id}`;
  const active = tabFromPath(pathname, id);

  // Opening the agent (from the list) lands on the tab used last. This layout
  // stays mounted while moving between tabs, so choosing Overview later is not
  // redirected.
  useEffect(() => {
    if (!hydrated) return;
    let live = true;
    // A real project (prj_…) comes from the API; other ids are the sample agents.
    type Found = { agent: Agent; project: ProjectAgent | null; employee: EmployeeSummary | null };
    const load: Promise<Found | null> = isProjectId(id)
      ? Promise.all([getProjectAgent(id), loadEmployee(id)]).then(([p, e]) =>
          p ? { agent: agentFromProject(p), project: p, employee: e } : null,
        )
      : getAgent(id).then((a) => (a ? { agent: a, project: null, employee: null } : null));
    load.then(
      (found) => {
        if (!live) return;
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
        const tab = landingTab(!!e, useStudio.getState().lastTabByAgent[id]);
        const own = tabPath(tabFromPath(here, id), !!e);
        if (a && here !== base && own === null) {
          // a tab this kind of agent doesn't have (an employee's Deploy): its first view
          setRedirecting(base);
          router.replace(base);
        } else if (a && here === base && tab !== "overview") {
          const to = `${base}${tabPath(tab, !!e)}`;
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
  const ready = !!agent && redirecting === null;
  const refresh = useCallback(async () => {
    if (!isProjectId(id)) return setAgent(await getAgent(id));
    const [p, e] = await Promise.all([getProjectAgent(id), loadEmployee(id)]);
    setProject(p);
    setEmployee(e);
    setAgent(p ? agentFromProject(p) : null);
  }, [id]);

  useEffect(() => {
    if (ready) setLastTab(id, active);
  }, [ready, id, active, setLastTab]);

  // Its results count as seen while its workspace is open (the Agents list's "New results"):
  // marked on opening and again on leaving, so a job that finished meanwhile was seen too.
  useEffect(() => {
    if (!ready) return;
    markOpened(id);
    return () => markOpened(id);
  }, [ready, id]);

  if (agent === null) notFound();

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      {failed ? (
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
            <EmployeeHeader agent={agent} project={project} employee={employee} onChange={setEmployee} />
          ) : project ? (
            <ProjectAgentHeader agent={agent} project={project} />
          ) : (
            <AgentHeader agent={agent} />
          )}
          <div className="mt-6">
            <AgentTabs agentId={id} active={active} tabs={tabsFor(!!employee)} />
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

/** The AI employee behind a project, or null (also when the list can't be read: the page
 *  then shows it as an ordinary agent rather than failing). */
function loadEmployee(projectId: string): Promise<EmployeeSummary | null> {
  return listEmployees().then(
    (all) => employeeFor(all, projectId),
    () => null,
  );
}
