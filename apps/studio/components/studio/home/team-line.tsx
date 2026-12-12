import Link from "next/link";
import { ChevronRight } from "lucide-react";
import { teamLine, type Home } from "@/lib/home";

/** The team in one line, linking to Agents. */
export function TeamLine({ team }: { team: Home["team"] }) {
  return (
    <section aria-labelledby="team-h" className="mt-11">
      <h2 id="team-h" className="mb-3.5 text-[17px] font-bold tracking-tight text-text">
        Your team
      </h2>
      <Link
        href="/agents"
        className="flex items-center justify-between gap-3 rounded-card border border-border bg-surface px-5 py-[18px] text-[15px] text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        <span>{teamLine(team)}</span>
        <ChevronRight className="size-4 shrink-0 text-muted" aria-hidden="true" />
      </Link>
    </section>
  );
}
