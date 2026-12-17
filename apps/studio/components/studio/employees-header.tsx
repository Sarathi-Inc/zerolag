import Link from "next/link";
import { Plus } from "lucide-react";
import { buttonVariants } from "@/components/ui/button";
import { newTeamHref } from "@/lib/new-agent";

export const EMPLOYEES_LEDE = "They work for you inside Zerolag — alone, or as a team that hands work to each other.";

/** The AI employees page's head: what they are, and the two ways to add one. */
export function EmployeesHeader() {
  return (
    <header className="flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-[30px] leading-[1.08] font-bold tracking-[-0.04em] text-text md:text-[38px]">AI employees</h1>
        <p className="mt-2 max-w-[62ch] text-[15.5px] text-pretty text-muted">{EMPLOYEES_LEDE}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Link href={newTeamHref()} className={buttonVariants({ variant: "secondary" })}>
          New team
        </Link>
        <Link href="/agents/new" className={buttonVariants({ variant: "primary" })}>
          <Plus aria-hidden="true" /> New AI employee
        </Link>
      </div>
    </header>
  );
}
