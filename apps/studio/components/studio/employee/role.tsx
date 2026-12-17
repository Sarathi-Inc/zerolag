"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { Pause, PencilLine, Play } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { getChanges, type EmployeePlan, type ProjectAgent } from "@/lib/data";
import { actionName, appName } from "@/lib/approvals";
import {
  listConnections,
  statusChip,
  type Connection,
} from "@/lib/connections";
import {
  pauseEmployee,
  resumeEmployee,
  routineWhen,
  type EmployeeSummary,
} from "@/lib/employees";
import {
  useEmployee,
  useIsCollaborator,
  useProject,
  useRefreshAgent,
} from "@/components/studio/agent-context";
import { changeLabel } from "@/components/studio/employee/employee-header";
import {
  CanAsk,
  collaboratorShown,
  showCanAsk,
} from "@/components/studio/employee/can-ask";
import { OutsideAccessSection } from "@/components/studio/employee/outside-access";
import { Routines } from "@/components/studio/employee/routines";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

const linkClass =
  "font-medium text-primary-ink underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function Block({
  id,
  title,
  note,
  action,
  wide = false,
  children,
}: {
  id: string;
  title: string;
  note?: ReactNode;
  action?: ReactNode;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <section
      aria-labelledby={id}
      className={cn(
        "flex min-w-0 flex-col gap-3 rounded-card border border-border bg-surface p-5",
        wide && "lg:col-span-2",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={id} className="text-[17px] font-semibold text-text">
          {title}
        </h2>
        {action}
      </div>
      <div className="min-w-0 text-[15px] text-text">{children}</div>
      {note ? <p className="text-[13px] text-muted">{note}</p> : null}
    </section>
  );
}

/** What an app lets the employee do, in words: every action, or the named ones. */
export function appActions(app: EmployeePlan["apps"][number]): string {
  if (!app.actions || app.actions.length === 0)
    return "Any action. Risky ones wait for your approval.";
  return app.actions.map(actionName).join(", ");
}

/** The learned rules as a list: one per line, without list marks. */
export function rulesList(text: string | null | undefined): string[] {
  return (text ?? "")
    .split("\n")
    .map((l) => l.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, "").trim())
    .filter(Boolean);
}

/** A sign-in that no longer works: it links to Connections, where it is reconnected. */
export const isBroken = (c: Pick<Connection, "status">) =>
  c.status === "expired" || c.status === "error";

/** What a collaborator reads in place of the routines' controls. */
export const ROUTINES_OWNER_ONLY =
  "Only the owner can turn routines on or run them.";

/** A collaborator's read-only list of the plan's routines. */
function PlanRoutines({ plan }: { plan: EmployeePlan }) {
  if (plan.routines.length === 0)
    return (
      <p className="text-muted">
        No routines: it works when it is asked in the chat.
      </p>
    );
  return (
    <ul aria-label="Routines" className="flex flex-col divide-y divide-border">
      {plan.routines.map((r) => (
        <li
          key={r.key}
          className="flex flex-col gap-0.5 py-3 first:pt-0 last:pb-0"
        >
          <span className="font-medium">{r.name}</span>
          <span className="text-[14px] text-muted">{routineWhen(r)}</span>
        </li>
      ))}
    </ul>
  );
}

export const NO_RULES =
  "No learned rules yet. When you correct it in Work, the correction becomes a saved test, and after a few it proposes rules for you to approve.";

/** The connected accounts and whether app connections are set up at all; null while loading. */
export type Accounts = {
  configured: boolean;
  connections: Connection[];
} | null;

/** The rules it follows now and the version they come from; null while loading. */
export type CurrentRules = {
  text: string | null;
  version: number | null;
} | null;

function AppAccounts({
  plan,
  accounts,
}: {
  plan: EmployeePlan;
  accounts: Accounts;
}) {
  if (plan.apps.length === 0)
    return <p className="text-muted">None. It works without apps.</p>;
  return (
    <ul className="flex flex-col divide-y divide-border">
      {plan.apps.map((a) => {
        const mine = accounts?.connections.filter((c) => c.app === a.app) ?? [];
        return (
          <li
            key={a.app}
            className="flex flex-col gap-1.5 py-3 first:pt-0 last:pb-0"
          >
            <div className="min-w-0">
              <span className="font-medium">{appName(a.app)}</span>
              <span className="text-muted"> · {appActions(a)}</span>
            </div>
            {accounts === null ? (
              <Skeleton className="h-6 w-40" />
            ) : mine.length ? (
              <ul className="flex flex-wrap gap-x-4 gap-y-1.5">
                {mine.map((c) => {
                  const chip = statusChip(c.status);
                  return (
                    <li key={c.id} className="flex min-w-0 items-center gap-2">
                      <span className="min-w-0 truncate font-mono text-[13px] text-muted">
                        {c.label}
                      </span>
                      {isBroken(c) ? (
                        <Link
                          href="/connections"
                          className="shrink-0 rounded-full focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
                        >
                          <StatusChip status={chip.status} label={chip.label} />
                        </Link>
                      ) : (
                        <StatusChip
                          status={chip.status}
                          label={chip.label}
                          className="shrink-0"
                        />
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : accounts.configured ? (
              <Link
                href="/connections"
                className="w-fit rounded-full focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
              >
                <StatusChip status="needs_attention" label="Not connected" />
              </Link>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

export interface RoleViewProps {
  projectId: string;
  name: string;
  plan: EmployeePlan | null | undefined;
  /** "Change its role", or "Review change" while a new plan waits */
  change: string;
  paused: boolean;
  busy: boolean;
  onToggle: () => void;
  /** the Routines block's list (loaded on its own) */
  routines: ReactNode;
  accounts: Accounts;
  rules: CurrentRules;
  /** the reader is a collaborator: pause, routines' controls and outside access are the owner's */
  collaborator?: boolean;
  /** the Can ask block's list (loaded on its own) */
  canAsk?: ReactNode;
}

/** The Role tab: what the AI employee does, each thing once. "Always allowed" lives in Approvals. */
export function RoleView(p: RoleViewProps) {
  const { plan } = p;
  if (!plan)
    return (
      <p className="text-[15px] text-muted">
        This agent&apos;s plan couldn&apos;t be read.
      </p>
    );
  const builder = `/agents/new/${p.projectId}`;
  const learning = `/agents/${p.projectId}/learning`;
  const rules = rulesList(p.rules?.text);
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <Block id="role-job-h" title="Its job" wide>
        <div className="flex flex-col gap-3">
          <p className="text-[13px] text-muted">{plan.role.name || p.name}</p>
          {plan.role.goals.length ? (
            <ul className="list-disc space-y-1 pl-5">
              {plan.role.goals.map((g, i) => (
                <li key={i}>{g}</li>
              ))}
            </ul>
          ) : null}
          {plan.role.instructions ? (
            <p className="whitespace-pre-line text-muted">
              {plan.role.instructions}
            </p>
          ) : null}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button variant="secondary" asChild>
              <Link href={builder}>
                <PencilLine aria-hidden="true" /> {p.change}
              </Link>
            </Button>
            {p.collaborator ? null : (
              <Button variant="tertiary" onClick={p.onToggle} disabled={p.busy}>
                {p.paused ? (
                  <Play aria-hidden="true" />
                ) : (
                  <Pause aria-hidden="true" />
                )}{" "}
                {p.paused ? "Resume" : "Pause"}
              </Button>
            )}
          </div>
        </div>
      </Block>
      {p.collaborator ? (
        <Block
          id="role-routines-h"
          title="Routines"
          wide
          note={ROUTINES_OWNER_ONLY}
        >
          <PlanRoutines plan={plan} />
        </Block>
      ) : (
        <>
          <Block
            id="role-routines-h"
            title="Routines"
            wide
            note="Each run shows in Work."
          >
            {p.routines}
          </Block>
          <Block id="role-outside-h" title="Outside access" wide>
            <OutsideAccessSection projectId={p.projectId} />
          </Block>
        </>
      )}
      <Block
        id="role-apps-h"
        title="App accounts it uses"
        note={
          p.collaborator ? (
            "It uses the owner's accounts. Anything in them waits for the owner's approval while you test."
          ) : (
            <>
              Connect and reconnect accounts in{" "}
              <Link href="/connections" className={linkClass}>
                Connections
              </Link>
              .
            </>
          )
        }
      >
        <AppAccounts plan={plan} accounts={p.accounts} />
      </Block>
      {p.canAsk ? (
        <Block id="role-can-ask-h" title="Can ask">
          {p.canAsk}
        </Block>
      ) : null}
      <Block
        id="role-asks-h"
        title={p.collaborator ? "Asks the owner first" : "Asks you first"}
        note={
          p.collaborator ? undefined : (
            <>
              Requests waiting for you are in{" "}
              <Link href="/approvals" className={linkClass}>
                Approvals
              </Link>
              .
            </>
          )
        }
      >
        <p>{plan.approvals || "Nothing. It only reads and reports."}</p>
      </Block>
      <Block
        id="role-rules-h"
        title="Rules it follows now"
        note={
          <>
            {p.rules?.version != null ? `From v${p.rules.version}. ` : ""}How
            they changed, and why, is in{" "}
            <Link href={learning} className={linkClass}>
              Learning
            </Link>
            .
          </>
        }
      >
        {p.rules === null ? (
          <Skeleton className="h-16 w-full" />
        ) : rules.length ? (
          <ul className="list-disc space-y-1 pl-5">
            {rules.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        ) : (
          <p className="text-muted">{NO_RULES}</p>
        )}
      </Block>
      <Block
        id="role-kb-h"
        title="Knowledge it reads"
        action={
          <Link
            href={builder}
            aria-label="Change the knowledge it reads"
            className={cn(linkClass, "text-[13px]")}
          >
            Change
          </Link>
        }
        note={
          <>
            The documents themselves are in{" "}
            <Link href="/knowledge" className={linkClass}>
              Knowledge
            </Link>
            .
          </>
        }
      >
        {plan.knowledgeBases.length ? (
          <ul aria-label="Knowledge it reads" className="flex flex-wrap gap-2">
            {plan.knowledgeBases.map((k) => (
              <li
                key={k}
                className="rounded-full bg-surface-muted px-3 py-1 text-[13px] text-text"
              >
                {k}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted">None.</p>
        )}
      </Block>
    </div>
  );
}

/** Loads what Role shows beyond the plan (accounts, current rules) and handles Pause/Resume. */
export function Role({
  project,
  employee,
}: {
  project: ProjectAgent;
  employee: EmployeeSummary;
}) {
  const refresh = useRefreshAgent();
  const collaborator = useIsCollaborator();
  const projectId = project.draft.id;
  const [busy, setBusy] = useState(false);
  const [accounts, setAccounts] = useState<Accounts>(null);
  const [rules, setRules] = useState<CurrentRules>(null);

  useEffect(() => {
    let live = true;
    // a collaborator's own accounts aren't the ones it uses: the apps show without a status
    if (!collaborator)
      listConnections().then(
        (r) => live && setAccounts(r),
        // the apps still show; only their account status is missing
        () => live && setAccounts({ configured: false, connections: [] }),
      );
    getChanges(projectId).then(
      (c) =>
        live && setRules({ text: c.currentRules ?? null, version: c.current }),
      () => live && setRules({ text: null, version: null }),
    );
    return () => {
      live = false;
    };
  }, [projectId, collaborator]);

  async function toggle() {
    setBusy(true);
    try {
      const next = await (
        employee.status === "paused" ? resumeEmployee : pauseEmployee
      )(employee.id);
      toast(
        next.status === "paused"
          ? "Paused. Its routines won't run."
          : "Resumed. Its routines run again.",
      );
      // the change is made: a failed re-read only leaves the page a moment behind
      await refresh().catch(() => {});
    } catch (e) {
      toast(errorMessage(e, "Couldn't change that — try again."));
    } finally {
      setBusy(false);
    }
  }

  const paused = employee.status === "paused";
  const plan = project.draft.prd?.employee;
  const isLead = !!project.draft.prd?.team;
  return (
    <RoleView
      projectId={projectId}
      name={employee.name}
      plan={plan}
      change={changeLabel(project)}
      paused={paused}
      busy={busy}
      onToggle={() => void toggle()}
      routines={
        collaborator ? null : (
          <Routines employeeId={employee.id} plan={plan} paused={paused} />
        )
      }
      accounts={
        collaborator ? { configured: false, connections: [] } : accounts
      }
      rules={rules}
      collaborator={collaborator}
      canAsk={
        showCanAsk(collaborator, isLead) ? (
          // a collaborator reads only the names its team plan already shows
          <CanAsk
            projectId={projectId}
            isLead={isLead}
            canEdit={!collaborator}
            shown={collaborator ? collaboratorShown(project.draft.team) : []}
          />
        ) : null
      }
    />
  );
}

/** The Role page: an AI employee's Role; other agents have none (the layout sends them on). */
export function RolePage() {
  const project = useProject();
  const employee = useEmployee();
  if (!project || !employee) return null;
  return <Role project={project} employee={employee} />;
}
