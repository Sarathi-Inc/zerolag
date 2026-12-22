"use client";

import { NO_ORG_LIMIT, TOTALS_NOTE, spendLine, type OrgBudget } from "@/lib/organisation";
import { SECTION_H } from "./name-section";

function Row({ label, spent, cap }: { label: string; spent: string; cap: string | null }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 rounded-card border border-border bg-surface px-4 py-2.5">
      <span className="w-24 shrink-0 text-[13px] text-muted">{label}</span>
      <span className="text-[15px] text-text tabular-nums">{spendLine(spent, cap)}</span>
      {cap === null ? <span className="text-[13px] text-muted">{NO_ORG_LIMIT}</span> : null}
    </div>
  );
}

/** The organisation's spend against its totals. Admins only; the platform admin sets the totals. */
export function BudgetSection({ budget }: { budget: OrgBudget }) {
  return (
    <section aria-labelledby="org-budget-h" className="flex flex-col gap-3">
      <h2 id="org-budget-h" className={SECTION_H}>
        Budget
      </h2>
      <div className="flex flex-col gap-2">
        <Row label="Today" spent={budget.spent_today} cap={budget.daily_cap_usd} />
        <Row label="This month" spent={budget.spent_this_month} cap={budget.monthly_cap_usd} />
      </div>
      <p className="text-[13px] text-muted">{TOTALS_NOTE}</p>
    </section>
  );
}
