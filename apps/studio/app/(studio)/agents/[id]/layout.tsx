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
import { AGENT_TABS, AgentTabs, isTabSlug, tabFromPath } from "@/components/studio/agent-tabs";
import { Skeleton } from "@/components/ui/skeleton";

export default function AgentLayout({ children }: { children: ReactNode }) {
  const { id } = useParams<{ id: string }>();
  const pathname = usePathname();
  const router = useRouter();
  const hydrated = useStoreHydrated();
  const setLastTab = useStudio((s) => s.setLastTab);
  const [agent, setAgent] = useState<Agent | null | undefined>(undefined);
  const [project, setProject] = useState<ProjectAgent | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [redirecting, setRedirecting] = useState(false);
  const base = `/agents/${id}`;
  const active = tabFromPath(pathname, id);

  // Opening the agent (from the list) lands on the tab used last. This layout
  // stays mounted while moving between tabs, so choosing Overview later is not
  // redirected.
  useEffect(() => {
    if (!hydrated) return;
    let live = true;
    // A real project (prj_…) comes from the API; other ids are the sample agents.
    const load: Promise<{ agent: Agent; project: ProjectAgent | null } | null> = isProjectId(id)
      ? getProjectAgent(id).then((p) => (p ? { agent: agentFromProject(p), project: p } : null))
      : getAgent(id).then((a) => (a ? { agent: a, project: null } : null));
    load.then(
      (found) => {
        if (!live) return;
        const p = found?.project;
        if (p && (p.draft.status === "conversing" || p.draft.status === "prd")) {
          // the plan isn't approved yet: its page is the conversation
          router.replace(`/agents/new/${id}`);
          return;
        }
        const a = found?.agent ?? null;
        const last = useStudio.getState().lastTabByAgent[id];
        if (a && window.location.pathname === base && isTabSlug(last) && last !== "overview") {
          setRedirecting(true);
          router.replace(`${base}${AGENT_TABS.find((t) => t.slug === last)!.path}`);
        }
        setProject(p ?? null);
        setAgent(a);
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [id, hydrated, base, router, attempt]);

  // Adjusting state while rendering: the redirect has landed once the path moves off the Overview.
  if (redirecting && pathname !== base) setRedirecting(false);
  const ready = !!agent && !redirecting;
  const refresh = useCallback(async () => {
    if (!isProjectId(id)) return setAgent(await getAgent(id));
    const p = await getProjectAgent(id);
    setProject(p);
    setAgent(p ? agentFromProject(p) : null);
  }, [id]);

  useEffect(() => {
    if (ready) setLastTab(id, active);
  }, [ready, id, active, setLastTab]);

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
        <AgentProvider value={{ agent, project, refresh }}>
          {project ? <ProjectAgentHeader agent={agent} project={project} /> : <AgentHeader agent={agent} />}
          <div className="mt-6">
            <AgentTabs agentId={id} active={active} />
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
