import type { Home } from "@/lib/home";

// The API's local date, read and shown as UTC so the browser's zone never shifts the day.
const DAY = new Intl.DateTimeFormat("en-GB", {
  weekday: "short",
  day: "numeric",
  month: "short",
  timeZone: "UTC",
});

/** This week's numbers on the deep-ink card. */
export function WeekCard({ week }: { week: Home["week"] }) {
  const tests = week.tests_total ? `${week.tests_passed} / ${week.tests_total}` : "None yet";
  return (
    <section
      aria-labelledby="week-h"
      className="relative overflow-hidden rounded-[22px] bg-deep p-6 text-deep-fg"
    >
      <span
        aria-hidden="true"
        className="pointer-events-none absolute -top-[40%] -right-[30%] size-[260px] rounded-full bg-[radial-gradient(closest-side,color-mix(in_srgb,var(--deep-accent)_32%,transparent),transparent)]"
      />
      <h2 id="week-h" className="relative font-mono text-[12.5px] font-medium text-deep-muted">
        This week · since {DAY.format(new Date(`${week.since_date}T00:00:00Z`))}
      </h2>
      <p className="relative mt-[18px] text-[15px] text-deep-muted">
        <span className="mb-1.5 block font-mono text-[52px] leading-none font-semibold tracking-[-0.04em] text-deep-fg">
          {week.jobs_done}
        </span>
        {week.jobs_done === 1 ? "job" : "jobs"} done by your team
      </p>
      <dl className="relative mt-[22px] grid gap-2.5 border-t border-deep-line pt-[18px] text-[13.5px]">
        <div className="flex justify-between gap-3">
          <dt className="text-deep-muted">Saved tests passing</dt>
          <dd
            className={
              week.tests_total && week.tests_passed === week.tests_total
                ? "font-mono font-semibold text-deep-ok"
                : "font-mono font-semibold"
            }
          >
            {tests}
          </dd>
        </div>
        <div className="flex justify-between gap-3">
          <dt className="text-deep-muted">Changes you approved</dt>
          <dd className="font-mono font-semibold">{week.versions_approved}</dd>
        </div>
        <div className="flex justify-between gap-3">
          <dt className="text-deep-muted">Changes undone</dt>
          <dd className="font-mono font-semibold">{week.reverts}</dd>
        </div>
      </dl>
    </section>
  );
}
