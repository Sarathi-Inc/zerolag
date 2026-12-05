"use client";

import { useEmployee, useProject } from "@/components/studio/agent-context";
import { Routines } from "@/components/studio/employee/routines";

// Schedules are AI employees' routines (Level 5): an employee's tab is its Routines. A plain
// agent has no schedule.
export default function Page() {
  const employee = useEmployee();
  const project = useProject();
  if (employee && project)
    return <Routines projectId={project.draft.id} employeeId={employee.id} plan={project.draft.prd?.employee} />;
  return (
    <section aria-labelledby="schedule-h" className="mx-auto w-full max-w-2xl rounded-card border border-border bg-surface px-6 py-10 sm:px-10">
      <h2 id="schedule-h" className="text-xl font-semibold text-text">
        Schedule
      </h2>
      <p className="mt-3 text-[15px] text-muted">
        This agent runs when it&apos;s called. For work on a schedule, describe it in a new chat, like &ldquo;every Monday
        at 8&rdquo;, and Zerolag plans an AI employee for it.
      </p>
    </section>
  );
}
