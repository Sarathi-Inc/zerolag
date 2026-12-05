"use client";

import { TimezoneSetting } from "@/components/studio/employee/timezone-setting";

export default function Page() {
  return (
    <section aria-labelledby="agent-settings-h" className="rounded-card border border-border bg-surface p-5">
      <h2 id="agent-settings-h" className="text-xl font-semibold text-text">
        Time zone
      </h2>
      <p className="mt-1 mb-4 text-[13px] text-muted">This is your account&apos;s time zone, shared by all your agents.</p>
      <TimezoneSetting />
    </section>
  );
}
