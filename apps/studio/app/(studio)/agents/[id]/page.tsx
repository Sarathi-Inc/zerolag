"use client";

import { Suspense, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useAgent, useEmployee, useProject, useRole } from "@/components/studio/agent-context";
import { PersonChat } from "@/components/studio/employee/shared-employee";
import { EmployeeChat } from "@/components/studio/employee/employee-chat";
import { landingTab, overviewView, tabPath } from "@/components/studio/agent-tabs";
import { chatKindFor } from "@/lib/employees";
import { useStudio } from "@/lib/store";

/** An AI employee's default view is its chat (a run's link names the thread and time). */
function EmployeeOverview() {
  const project = useProject()!;
  const employee = useEmployee()!;
  const role = useRole();
  const params = useSearchParams();
  // a co-editor uses it as themselves: their own conversation and routines, not helper mode
  if (chatKindFor(role) === "person") return <PersonChat projectId={project.draft.id} />;
  return (
    <EmployeeChat
      projectId={project.draft.id}
      employee={employee}
      thread={params.get("thread")}
      at={params.get("at")}
      outside={params.get("outside") === "1"}
      handoff={params.get("handoff") === "1"}
      trace={params.get("trace")}
      collaborator={role === "collaborator"}
    />
  );
}

/** Another agent has no view of its own here: it opens on its landing tab (Try, or the tab used
 *  last). Opening the agent redirects in the layout; this covers a link to the bare path. */
function Landing() {
  const { id } = useAgent();
  const router = useRouter();
  const editor = useRole() === "editor";
  useEffect(() => {
    const tab = landingTab(false, useStudio.getState().lastTabByAgent[id], editor);
    router.replace(`/agents/${id}${tabPath(tab, false, editor) ?? "/try"}`);
  }, [id, router, editor]);
  return null;
}

export default function Page() {
  const employee = useEmployee();
  if (overviewView(!!employee) === "chat")
    return (
      <Suspense>
        <EmployeeOverview />
      </Suspense>
    );
  return <Landing />;
}
