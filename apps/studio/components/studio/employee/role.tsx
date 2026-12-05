"use client";

import type { ReactNode } from "react";
import type { EmployeePlan } from "@/lib/data";
import { actionName, appName } from "@/lib/approvals";
import { Permissions } from "@/components/studio/approvals/permissions";

function Block({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="rounded-card border border-border bg-surface p-5">
      <h2 id={id} className="text-[13px] font-medium text-muted">
        {title}
      </h2>
      <div className="mt-2 text-[15px] text-text">{children}</div>
    </section>
  );
}

/** What an app lets the employee do, in words: every action, or the named ones. */
export function appActions(app: EmployeePlan["apps"][number]): string {
  if (!app.actions || app.actions.length === 0) return "Any action. Risky ones wait for your approval.";
  return app.actions.map(actionName).join(", ");
}

export const CHANGE_HINT = "To change any of this, use Change at the top. Approving the new plan updates it.";

/** The Role tab: a read-only view of the employee's plan. */
export function RoleView({ name, plan }: { name: string; plan: EmployeePlan | null | undefined }) {
  if (!plan) return <p className="text-[15px] text-muted">This agent&apos;s plan couldn&apos;t be read.</p>;
  return (
    <div className="flex flex-col gap-4">
      <p className="text-[13px] text-muted">{CHANGE_HINT}</p>
      <Block id="role-name-h" title="Name">
        {plan.role.name || name}
      </Block>
      <Block id="role-goals-h" title="Goals">
        {plan.role.goals.length ? (
          <ul className="list-disc space-y-1 pl-5">
            {plan.role.goals.map((g, i) => (
              <li key={i}>{g}</li>
            ))}
          </ul>
        ) : (
          "None"
        )}
      </Block>
      <Block id="role-instr-h" title="Instructions">
        <p className="whitespace-pre-line">{plan.role.instructions}</p>
      </Block>
      <Block id="role-apps-h" title="Apps">
        {plan.apps.length ? (
          <ul className="flex flex-col gap-1">
            {plan.apps.map((a) => (
              <li key={a.app}>
                <span className="font-medium">{appName(a.app)}</span>
                <span className="text-muted"> · {appActions(a)}</span>
              </li>
            ))}
          </ul>
        ) : (
          "None"
        )}
      </Block>
      {plan.knowledgeBases.length ? (
        <Block id="role-kb-h" title="Knowledge">
          {plan.knowledgeBases.join(", ")}
        </Block>
      ) : null}
      <Block id="role-appr-h" title="What needs your approval">
        {plan.approvals}
      </Block>
    </div>
  );
}

/** The Permissions tab: the plan's apps, then the actions always allowed (each revocable). */
export function PermissionsView({ agentId, plan }: { agentId: string; plan: EmployeePlan | null | undefined }) {
  const apps = plan?.apps ?? [];
  return (
    <div className="flex flex-col gap-8">
      <section aria-labelledby="perm-apps-h" className="flex flex-col gap-3">
        <h2 id="perm-apps-h" className="text-xl font-semibold text-text">
          Apps it can use
        </h2>
        <div className="rounded-card border border-border bg-surface p-5">
          {apps.length ? (
            <ul className="flex flex-col divide-y divide-border">
              {apps.map((a) => (
                <li key={a.app} className="py-2 first:pt-0 last:pb-0 text-[15px]">
                  <span className="font-medium text-text">{appName(a.app)}</span>
                  <span className="text-muted"> · {appActions(a)}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-[15px] text-muted">No apps. Use Change to add one.</p>
          )}
        </div>
        <p className="text-[13px] text-muted">Connect or reconnect apps on the Connections page.</p>
      </section>
      <Permissions agentId={agentId} />
    </div>
  );
}
