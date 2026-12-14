"use client";

import Link from "next/link";
import { BadgeCheck, Bell, Brain, CircleAlert, PlugZap, Sparkles, Zap, type LucideIcon } from "lucide-react";
import { buttonVariants } from "@/components/ui/button";
import { needLink, openNotice, type Need } from "@/lib/home";
import { cn } from "@/lib/utils";

const ICON: Record<Need["kind"], { icon: LucideIcon; tint: string }> = {
  approvals: { icon: BadgeCheck, tint: "bg-primary-soft text-primary" },
  delegate: { icon: Zap, tint: "bg-warning/15 text-warning" },
  proposal: { icon: Sparkles, tint: "bg-primary-soft text-primary" },
  connection: { icon: PlugZap, tint: "bg-warning/15 text-warning" },
  memories: { icon: Brain, tint: "bg-surface-muted text-muted" },
  stopped: { icon: CircleAlert, tint: "bg-danger/10 text-danger" },
  notice: { icon: Bell, tint: "bg-warning/15 text-warning" },
};

// the index too: two connections can share an app and label
const key = (n: Need, i: number) =>
  `${n.kind}-${"notice_id" in n ? n.notice_id : "agent_id" in n && n.agent_id ? n.agent_id : "app" in n ? `${n.app}-${n.label ?? ""}` : ""}-${i}`;

/** Notices shown in Needs you, newest first; older ones stay in each agent's Learning tab. */
export const MAX_NOTICES = 10;

/** The needs to show: every other kind, and the first `MAX_NOTICES` notices. */
export function shownNeeds(needs: Need[]): Need[] {
  let notices = 0;
  return needs.filter((n) => n.kind !== "notice" || ++notices <= MAX_NOTICES);
}

/** What needs the person now: one row per thing, each linking to where it is handled. */
export function NeedsYou({ needs: all }: { needs: Need[] }) {
  const needs = shownNeeds(all);
  return (
    <section aria-labelledby="needs-h">
      <h2 id="needs-h" className="mb-3.5 text-[17px] font-bold tracking-tight text-text">
        Needs you
      </h2>
      <div className="overflow-hidden rounded-card border border-border bg-surface">
        {needs.length === 0 ? (
          <div className="flex items-center gap-3.5 px-5 py-[22px] text-[14.5px] text-muted">
            <span className="grid size-[42px] shrink-0 place-items-center rounded-[13px] bg-success/15 text-success">
              <BadgeCheck className="size-[19px]" aria-hidden="true" />
            </span>
            Nothing needs you right now.
          </div>
        ) : (
          <ul aria-labelledby="needs-h">
            {needs.map((need, i) => {
              const { title, detail, href, cta } = needLink(need);
              const { icon: Icon, tint } = ICON[need.kind];
              const id = `need-${i}`;
              return (
                <li
                  key={key(need, i)}
                  className="grid grid-cols-[38px_minmax(0,1fr)] items-center gap-4 border-border p-4 sm:grid-cols-[42px_minmax(0,1fr)_auto] sm:px-5 sm:py-[18px] border-t first:border-t-0"
                >
                  <span className={cn("grid size-[38px] place-items-center rounded-[13px] sm:size-[42px]", tint)}>
                    <Icon className="size-[19px]" aria-hidden="true" />
                  </span>
                  <div className="min-w-0">
                    <p id={id} className="text-[15px] font-semibold tracking-tight text-text">
                      {title}
                    </p>
                    <p className="mt-0.5 text-[13.5px] text-muted">{detail}</p>
                  </div>
                  <Link
                    href={href}
                    aria-describedby={id}
                    onClick={need.kind === "notice" ? () => openNotice(need.notice_id) : undefined}
                    className={cn(
                      buttonVariants({ variant: "secondary", size: "sm" }),
                      "col-start-2 justify-self-start sm:col-start-auto sm:justify-self-auto",
                    )}
                  >
                    {cta}
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </section>
  );
}
