"use client";

import { useEmployee } from "@/components/studio/agent-context";

// Schedules are AI employees' routines (Level 5), shown in their Role (the layout sends an
// employee's old /schedule there). A plain agent has no schedule.
export default function Page() {
  const employee = useEmployee();
  if (employee) return null;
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
