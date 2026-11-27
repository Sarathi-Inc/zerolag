"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { notFound, useParams, usePathname, useRouter } from "next/navigation";
import { getAgent, type Agent } from "@/lib/data";
import { useStoreHydrated, useStudio } from "@/lib/store";
import { AgentProvider } from "@/components/studio/agent-context";
import { AgentHeader } from "@/components/studio/agent-header";
import { AGENT_TABS, AgentTabs, isTabSlug, tabFromPath } from "@/components/studio/agent-tabs";
import { Skeleton } from "@/components/ui/skeleton";

export default function AgentLayout({ children }: { children: ReactNode }) {
  const { id } = useParams<{ id: string }>();
  const pathname = usePathname();
  const router = useRouter();
  const hydrated = useStoreHydrated();
  const setLastTab = useStudio((s) => s.setLastTab);
  const [agent, setAgent] = useState<Agent | null | undefined>(undefined);
  const [redirecting, setRedirecting] = useState(false);
  const base = `/agents/${id}`;
  const active = tabFromPath(pathname, id);

  // Opening the agent (from the list) lands on the tab used last. This layout
  // stays mounted while moving between tabs, so choosing Overview later is not
  // redirected.
  useEffect(() => {
    if (!hydrated) return;
    let live = true;
    getAgent(id).then((a) => {
      if (!live) return;
      const last = useStudio.getState().lastTabByAgent[id];
      if (a && window.location.pathname === base && isTabSlug(last) && last !== "overview") {
        setRedirecting(true);
        router.replace(`${base}${AGENT_TABS.find((t) => t.slug === last)!.path}`);
      }
      setAgent(a);
    });
    return () => {
      live = false;
    };
  }, [id, hydrated, base, router]);

  // Adjusting state while rendering: the redirect has landed once the path moves off the Overview.
  if (redirecting && pathname !== base) setRedirecting(false);
  const ready = !!agent && !redirecting;
  const refresh = useCallback(async () => setAgent(await getAgent(id)), [id]);

  useEffect(() => {
    if (ready) setLastTab(id, active);
  }, [ready, id, active, setLastTab]);

  if (agent === null) notFound();

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      {agent && ready ? (
        <AgentProvider value={{ agent, refresh }}>
          <AgentHeader agent={agent} />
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
