"use client";

import { useEmployee, useProject } from "@/components/studio/agent-context";
import { ProjectChanges } from "@/components/studio/project-changes";
import { ProjectFeedback } from "@/components/studio/project-feedback";

// An AI employee's Learning: a waiting proposal first, then its versions with Go back, its saved
// tests and the feedback inbox. Other agents have no Learning yet (the layout sends them on).
export default function Page() {
  const project = useProject();
  const employee = useEmployee();
  if (!project || !employee) return null;
  return (
    <div className="flex flex-col gap-10">
      <ProjectChanges projectId={project.draft.id} template="employee" learning />
      <ProjectFeedback projectId={project.draft.id} hasMemory={!!project.draft.prd?.memory} template="employee" />
    </div>
  );
}
