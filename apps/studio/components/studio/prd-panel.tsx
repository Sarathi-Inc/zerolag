"use client";

import { useId, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { ChevronRight, FileText, Users, X } from "lucide-react";
import { RadioGroup as RadioGroupPrimitive } from "radix-ui";
import { taskWords, toolWords, type EmployeePlan, type KnowledgePlan, type MemoryPlan, type ModelTierName, type Prd, type PrdField, type TeamMemberView } from "@/lib/data";
import { routineWhen } from "@/lib/employees";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { StatusChip } from "./status-chip";
import { DESKTOP, MOBILE, useMediaQuery } from "@/lib/use-media-query";
import { cn } from "@/lib/utils";

const TEMPLATE_LABEL: Record<Prd["template"], string> = {
  chat: "Chat agent",
  io: "One-shot tool",
  task: "Long-running agent",
  employee: "AI employee",
};
export const TIER_LABEL: Record<ModelTierName, string> = { small: "Small model", standard: "Standard model" };
const TIER_SHORT: Record<ModelTierName, string> = { small: "Small", standard: "Standard" };
const TIER_HINT: Record<ModelTierName, string> = {
  small: "Fast and low-cost.",
  standard: "Smarter, costs more.",
};

export interface PrdPanelProps {
  prd: Prd;
  open: boolean;
  onClose: () => void;
  /**
   * null once the plan is approved: the panel is then read only. Gets the model
   * size the person switched to, if they changed it. Resolve false (or reject)
   * to unlock Approve again.
   */
  onApprove: ((tierOverride?: ModelTierName) => Promise<boolean | void>) | null;
  onRequestChanges: () => void;
  /** Shown instead of Approve when someone else approves this plan (a collaborator on an AI employee). */
  approvedBy?: string;
  /** Where focus goes when a sheet closes; call preventDefault to take it. */
  onCloseAutoFocus?: (e: Event) => void;
  /** the agent (project) id, for the link to its Setup (where its knowledge is) */
  agentId?: string;
  /** company knowledge names in the plan that match no knowledge base now */
  knowledgeMissing?: string[];
  /** a team lead's members as the plan shows them (the draft's `team`) */
  team?: TeamMemberView[] | null;
}

function VersionChip({ version }: { version: number }) {
  return (
    <span className="inline-flex h-6 items-center rounded-full border border-border bg-surface-muted px-2 text-xs font-medium text-text">
      v{version}
    </span>
  );
}

function Field({
  id,
  label,
  changed,
  version,
  children,
}: {
  id: PrdField;
  label: string;
  changed: boolean;
  version: number;
  children: ReactNode;
}) {
  return (
    <div
      data-testid={`prd-field-${id}`}
      data-changed={changed}
      className={cn("flex flex-col gap-1.5 rounded-input", changed && "-mx-3 bg-primary-soft px-3 py-3")}
    >
      <dt className="flex items-center gap-2 text-xs font-medium tracking-[0.08em] text-muted uppercase">
        <span>{label}</span>
        {changed ? (
          <span className="rounded-full bg-surface px-2 py-0.5 text-[11px] font-medium tracking-normal text-primary-ink normal-case">
            Updated in v{version}
          </span>
        ) : null}
      </dt>
      <dd className="text-[15px] leading-6 text-text">{children}</dd>
    </div>
  );
}

function Bullets({ items }: { items: string[] }) {
  return (
    <ul className="flex list-disc flex-col gap-1 pl-5 marker:text-muted">
      {items.map((i) => (
        <li key={i}>{i}</li>
      ))}
    </ul>
  );
}

/** The plan's tools in plain words, as the plan panel lists them; null when it has none. */
export function ToolList({ tools, label }: { tools: Prd["tools"] | undefined; label?: string }) {
  const words = toolWords(tools);
  if (!words.length) return null;
  return (
    <ul aria-label={label} className="flex list-disc flex-col gap-1 pl-5 marker:text-muted">
      {words.map((w) => (
        <li key={w}>{w}</li>
      ))}
    </ul>
  );
}

/** Small ↔ standard switch on the plan's model line. */
function TierSwitch({ value, onChange }: { value: ModelTierName; onChange: (t: ModelTierName) => void }) {
  return (
    <RadioGroupPrimitive.Root
      aria-label="Model size"
      value={value}
      onValueChange={(v) => onChange(v as ModelTierName)}
      orientation="horizontal"
      className="inline-flex w-fit rounded-button border border-border bg-surface-muted p-0.5"
    >
      {(["small", "standard"] as const).map((t) => (
        <RadioGroupPrimitive.Item
          key={t}
          value={t}
          className="h-8 rounded-[calc(var(--radius-button)-2px)] px-3 text-[13px] font-medium text-muted transition-colors duration-150 outline-none hover:text-text focus-visible:ring-2 focus-visible:ring-primary data-[state=checked]:bg-surface data-[state=checked]:text-text data-[state=checked]:shadow-sm"
        >
          {TIER_SHORT[t]}
        </RadioGroupPrimitive.Item>
      ))}
    </RadioGroupPrimitive.Root>
  );
}

export const MISSING_LABEL = "Missing";

/** A knowledge agent's documents: its own (yes/no), the company knowledge bases it names
 *  (a name that matches no base now is marked missing) and a link to its Setup. */
export function KnowledgeSection({
  knowledge,
  agentId,
  missing: missingNames = [],
}: {
  knowledge: KnowledgePlan;
  agentId?: string;
  missing?: string[];
}) {
  const missing = new Set(missingNames);
  return (
    <div className="flex flex-col gap-2">
      <p>{knowledge.purpose}</p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[14px]">
        <dt className="text-muted">Own documents</dt>
        <dd>{knowledge.ownDocuments ? "Yes" : "No"}</dd>
        <dt className="text-muted">Company collections</dt>
        <dd>
          {knowledge.companyKnowledge.length ? (
            <ul aria-label="Company collections" className="flex flex-col gap-1">
              {knowledge.companyKnowledge.map((name) => (
                <li key={name} className="flex flex-wrap items-center gap-2">
                  <span>{name}</span>
                  {missing.has(name) ? (
                    <span className="rounded-full bg-surface-muted px-2 py-0.5 text-[11px] font-medium text-danger">
                      {MISSING_LABEL}
                    </span>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : (
            "None"
          )}
        </dd>
      </dl>
      {knowledge.mustCite ? <p className="text-[13px] text-muted">Cites the document and page for each answer.</p> : null}
      {agentId ? (
        <Link href={`/agents/${agentId}/setup`} className="w-fit text-[13px] font-medium text-primary-ink underline-offset-2 hover:underline">
          Add documents in its Setup
        </Link>
      ) : (
        <p className="text-[13px] text-muted">Add documents in the agent&rsquo;s Setup.</p>
      )}
    </div>
  );
}

export const memoryRetentionText = (days: number | null) =>
  days === null ? "Kept until deleted" : `Kept for ${days} ${days === 1 ? "day" : "days"}`;

/** What a chat agent remembers about each person, and for how long. */
export function MemorySection({ memory }: { memory: MemoryPlan }) {
  return (
    <div className="flex flex-col gap-2">
      <Bullets items={memory.remember} />
      <p className="text-[13px] text-muted">{memoryRetentionText(memory.retentionDays)}</p>
    </div>
  );
}

/** An AI employee's plan: its role, apps, routines (timing in plain words), knowledge and
 *  what waits for approval. Nothing is built: approving it starts the employee. */
export function EmployeeSection({ employee }: { employee: EmployeePlan }) {
  return (
    <div className="flex flex-col gap-3">
      <p className="font-medium text-text">{employee.role.name}</p>
      <Bullets items={employee.role.goals} />
      <p className="whitespace-pre-line text-[14px] text-muted">{employee.role.instructions}</p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[14px]">
        <dt className="text-muted">Apps</dt>
        <dd>{employee.apps.length ? employee.apps.map((a) => capitalize(a.app)).join(", ") : "None"}</dd>
        {employee.knowledgeBases.length ? (
          <>
            <dt className="text-muted">Knowledge</dt>
            <dd>{employee.knowledgeBases.join(", ")}</dd>
          </>
        ) : null}
        <dt className="text-muted">Approvals</dt>
        <dd>{employee.approvals}</dd>
      </dl>
      {employee.routines.length ? (
        <ul aria-label="Routines" className="flex flex-col gap-2">
          {employee.routines.map((r) => (
            <li key={r.key} className="rounded-input border border-border bg-surface p-3">
              <p className="text-[15px] font-medium text-text">{r.name}</p>
              <p className="text-[13px] text-muted">{routineWhen(r)}</p>
              <p className="mt-1 text-[14px] text-text">{r.instructions}</p>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-[13px] text-muted">No routines: it works when you message it.</p>
      )}
    </div>
  );
}

export const APPROVE_TEAM = "Approve team";
export const MEMBER_NEW = "New";
export const MEMBER_YOURS = "Yours";
export const MEMBER_MISSING = "Not found";
/** A team plan's one approval covers the lead and every new member's plan. */
export const TEAM_APPROVAL_NOTE = "One approval builds the new members, then starts the lead.";

/** A lead's team: one row per member (new or one of yours, and why), a new member's full plan
 *  behind a disclosure, and how they work together. */
export function TeamSection({ members, how }: { members: TeamMemberView[]; how: string }) {
  return (
    <div className="flex flex-col gap-3">
      <ul aria-label="Team members" className="flex flex-col gap-2">
        {members.map((m, i) => {
          const label = !m.found ? MEMBER_MISSING : m.new ? MEMBER_NEW : MEMBER_YOURS;
          const kind = m.template ? TEMPLATE_LABEL[m.template] : null;
          const head = (
            <div className="flex min-w-0 flex-1 flex-col gap-0.5">
              <span className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-text">{m.name ?? m.role}</span>
                <span
                  className={cn(
                    "rounded-full px-2 py-0.5 text-[11px] font-medium",
                    !m.found
                      ? "bg-surface-muted text-danger"
                      : m.new
                        ? "bg-primary-soft text-primary-ink"
                        : "bg-surface-muted text-text",
                  )}
                >
                  {label}
                </span>
              </span>
              <span className="text-[13px] text-muted">
                {m.role}
                {kind ? ` · ${kind}` : null}
              </span>
              <span className="text-[14px] text-text">{m.why}</span>
            </div>
          );
          return (
            <li key={m.agentId ?? `${m.role}-${i}`} className="rounded-input border border-border bg-surface p-3">
              {m.new && m.plan ? (
                <details className="group">
                  <summary className="flex cursor-pointer list-none items-start gap-2 rounded-input outline-none focus-visible:ring-2 focus-visible:ring-primary [&::-webkit-details-marker]:hidden">
                    <ChevronRight
                      aria-hidden="true"
                      className="mt-1 size-4 shrink-0 text-muted transition-transform duration-150 group-open:rotate-90"
                    />
                    {head}
                  </summary>
                  <div aria-label={`${m.name ?? m.role}'s plan`} role="group" className="mt-3 border-t border-border pt-3">
                    <PrdFields prd={m.plan} tier={m.plan.modelTier.tier} onTier={null} agentId={m.agentId ?? undefined} />
                  </div>
                </details>
              ) : (
                <div className="flex items-start gap-2 pl-6">{head}</div>
              )}
            </li>
          );
        })}
      </ul>
      {how ? <p className="text-[14px] text-muted">{how}</p> : null}
    </div>
  );
}

const capitalize = (t: string) => t.charAt(0).toUpperCase() + t.slice(1);
/** The server's reason for the model size, as a sentence (its "small: " prefix dropped). */
export const tierReason = (prd: Prd) => capitalize(prd.modelTier.reason.replace(/^\w+:\s*/, ""));

export function PrdFields({
  prd,
  tier,
  onTier,
  agentId,
  knowledgeMissing,
  team,
}: {
  prd: Prd;
  tier: ModelTierName;
  /** null when read only */
  onTier: ((t: ModelTierName) => void) | null;
  agentId?: string;
  knowledgeMissing?: string[];
  /** the lead's members as the draft shows them; falls back to the plan's own list */
  team?: TeamMemberView[] | null;
}) {
  const changed = (f: PrdField) => !!prd.changed?.includes(f);
  const reason = tierReason(prd);
  const suggested = prd.modelTier.tier;
  const tools = toolWords(prd.tools);
  const f = (id: PrdField, label: string, body: ReactNode) => (
    <Field id={id} label={label} changed={changed(id)} version={prd.version}>
      {body}
    </Field>
  );
  return (
    <dl className="flex flex-col gap-5">
      {f("job", "Job", prd.job)}
      {f("template", "Template", TEMPLATE_LABEL[prd.template])}
      {f("input", "Input", prd.input)}
      {f("output", "Output", prd.output)}
      {/* only tool agents list tools, unless a change just removed them all */}
      {tools.length || changed("tools")
        ? f(
            "tools",
            "Tools",
            tools.length ? (
              <ToolList tools={prd.tools} />
            ) : (
              <span className="text-muted">None — it answers from its instructions.</span>
            ),
          )
        : null}
      {prd.template === "task" && prd.task ? f("task", "Long task", <Bullets items={taskWords(prd.task)} />) : null}
      {prd.template === "employee" && prd.employee ? f("employee", "AI employee", <EmployeeSection employee={prd.employee} />) : null}
      {prd.team ? f("team", "Team", <TeamSection members={team ?? teamFromPlan(prd)} how={prd.team.how} />) : null}
      {prd.knowledge ? f("knowledge", "Knowledge", <KnowledgeSection knowledge={prd.knowledge} agentId={agentId} missing={knowledgeMissing} />) : null}
      {prd.memory ? f("memory", "Memory", <MemorySection memory={prd.memory} />) : null}
      {f("rules", "Rules", <Bullets items={prd.rules} />)}
      {f("outOfScope", "Not doing", <Bullets items={prd.outOfScope} />)}
      {f("tone", "Tone", prd.tone)}
      {f(
        "examples",
        "Examples",
        <ul className="flex flex-col gap-2">
          {prd.examples.map((ex) => (
            <li key={ex.input} className="rounded-input border border-border bg-surface p-3">
              <p className="text-[15px] text-text">&ldquo;{ex.input}&rdquo;</p>
              <ul aria-label="Checks" className="mt-2 flex flex-wrap gap-1.5">
                {ex.checks.map((c) => (
                  <li key={c} className="rounded-md bg-surface-muted px-2 py-0.5 font-mono text-xs text-text">
                    {c}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>,
      )}
      {f(
        "modelTier",
        "Model",
        onTier ? (
          <div className="flex flex-col gap-2">
            <TierSwitch value={tier} onChange={onTier} />
            <span className="block text-[13px] text-muted">
              {tier === suggested
                ? reason
                : `${TIER_HINT[tier]} Zerolag suggested ${TIER_SHORT[suggested].toLowerCase()}: ${reason.charAt(0).toLowerCase()}${reason.slice(1)}`}
            </span>
          </div>
        ) : (
          <>
            <span className="font-medium">{TIER_LABEL[prd.modelTier.tier]}</span>
            <span className="block text-[13px] text-muted">{reason}</span>
          </>
        ),
      )}
    </dl>
  );
}

export function Actions({
  onApprove,
  onRequestChanges,
  approvedBy,
  tierOverride,
  approveLabel = "Approve",
}: Pick<PrdPanelProps, "onApprove" | "onRequestChanges" | "approvedBy"> & {
  tierOverride?: ModelTierName;
  approveLabel?: string;
}) {
  const [clicked, setClicked] = useState(false);
  const once = useRef(false);
  if (onApprove && approvedBy) {
    return (
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <p role="status" className="text-[13px] text-muted">
          {approvedBy}
        </p>
        <Button variant="secondary" onClick={onRequestChanges}>
          Request changes
        </Button>
      </div>
    );
  }
  if (!onApprove) {
    return (
      <div className="flex items-center gap-2 text-[13px] text-muted">
        <StatusChip status="completed" label="Approved" />
        This is the plan Zerolag will build.
      </div>
    );
  }
  return (
    <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
      <Button variant="secondary" onClick={onRequestChanges} disabled={clicked}>
        Request changes
      </Button>
      <Button
        disabled={clicked}
        onClick={() => {
          if (once.current) return;
          once.current = true;
          setClicked(true);
          void (async () => {
            let ok = false;
            try {
              ok = (await onApprove(tierOverride)) !== false;
            } catch {
              ok = false;
            }
            if (!ok) {
              once.current = false;
              setClicked(false);
            }
          })();
        }}
      >
        {approveLabel}
      </Button>
    </div>
  );
}

/**
 * The plan for review. A side panel beside the chat on desktop, an overlay
 * sheet on tablet and a full-screen sheet on mobile.
 */
export function PrdPanel({
  prd,
  open,
  onClose,
  onApprove,
  onRequestChanges,
  approvedBy,
  onCloseAutoFocus,
  agentId,
  knowledgeMissing,
  team,
}: PrdPanelProps) {
  const desktop = useMediaQuery(DESKTOP);
  const mobile = useMediaQuery(MOBILE);
  const titleId = useId();
  const subtitle = onApprove
    ? prd.team
      ? `Review the plan and its team, then approve it or ask for changes. ${TEAM_APPROVAL_NOTE}`
      : "Review the plan, then approve it or ask for changes."
    : "The approved plan for this agent.";
  /** the model size picked for this version; a new version starts from the server's choice */
  const [picked, setPicked] = useState<{ version: number; tier: ModelTierName } | null>(null);
  const tier = picked && picked.version === prd.version ? picked.tier : prd.modelTier.tier;
  const tierOverride = tier !== prd.modelTier.tier ? tier : undefined;

  const header = (title: ReactNode, description: ReactNode, close: ReactNode) => (
    <div className="flex items-start gap-3 border-b border-border px-5 py-4">
      <div className="min-w-0 flex-1">
        <p className="text-xs font-medium tracking-[0.14em] text-muted">PLAN</p>
        <div className="mt-1 flex flex-wrap items-center gap-2">
          {title}
          <VersionChip version={prd.version} />
        </div>
        {description}
      </div>
      {close}
    </div>
  );
  const closeButton = (
    <Button variant="tertiary" size="icon" aria-label="Close plan" onClick={onClose} className="-mt-1 -mr-2">
      <X />
    </Button>
  );
  const body = (
    <div
      role="region"
      aria-label="Plan details"
      tabIndex={0}
      className="min-h-0 flex-1 overflow-y-auto px-5 py-5 outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
    >
      <PrdFields
        prd={prd}
        tier={tier}
        onTier={onApprove ? (t) => setPicked({ version: prd.version, tier: t }) : null}
        agentId={agentId}
        knowledgeMissing={knowledgeMissing}
        team={team}
      />
    </div>
  );
  const footer = (
    <div className="border-t border-border px-5 py-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
      <Actions
        key={prd.version}
        onApprove={onApprove}
        onRequestChanges={onRequestChanges}
        approvedBy={approvedBy}
        tierOverride={tierOverride}
        approveLabel={prd.team ? APPROVE_TEAM : undefined}
      />
    </div>
  );

  if (desktop) {
    if (!open) return null;
    return (
      <aside
        data-testid="prd-panel"
        aria-labelledby={titleId}
        className="flex w-[44%] shrink-0 flex-col overflow-hidden rounded-card border border-border bg-surface motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-right-4 motion-safe:duration-200"
      >
        {header(
          <h2 id={titleId} className="text-xl font-semibold text-text">
            {prd.name}
          </h2>,
          <p className="mt-1 text-[13px] text-muted">{subtitle}</p>,
          closeButton,
        )}
        {body}
        {footer}
      </aside>
    );
  }

  return (
    <Sheet open={open} onOpenChange={(v) => !v && onClose()}>
      <SheetContent
        data-testid="prd-panel"
        side="right"
        showCloseButton={false}
        onCloseAutoFocus={onCloseAutoFocus}
        className={cn(
          "gap-0 bg-surface",
          mobile
            ? "data-[side=right]:w-full data-[side=right]:border-l-0 data-[side=right]:sm:max-w-none"
            : "data-[side=right]:w-[min(560px,92vw)] data-[side=right]:sm:max-w-none",
        )}
      >
        {header(
          <SheetTitle asChild>
            <h2 className="text-xl font-semibold text-text">{prd.name}</h2>
          </SheetTitle>,
          <SheetDescription className="mt-1 text-[13px] text-muted">{subtitle}</SheetDescription>,
          closeButton,
        )}
        {body}
        {footer}
      </SheetContent>
    </Sheet>
  );
}

/** The plan's own member list, before the draft's names arrive (or from an old response). */
export function teamFromPlan(prd: Prd): TeamMemberView[] {
  return (prd.team?.members ?? []).map((m) => ({
    role: m.role,
    why: m.why,
    new: !!m.draftKey,
    agentId: m.agentId ?? null,
    name: null,
    template: null,
    found: true,
    ready: false,
    plan: null,
  }));
}

/** "Team of 3 · 2 new" for the plan card. */
export function teamSummary(prd: Prd): string {
  const members = prd.team?.members ?? [];
  const added = members.filter((m) => m.draftKey).length;
  return `Team of ${members.length}${added ? ` · ${added} new` : ""}`;
}

/** The plan's summary card in the conversation; opens the panel. */
export function PlanCard({ prd, approved, onOpen }: { prd: Prd; approved: boolean; onOpen: () => void }) {
  return (
    <div className="flex items-center gap-3 rounded-card border border-border bg-surface p-3 pl-4 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200">
      <span aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
        {prd.team ? <Users className="size-4" /> : <FileText className="size-4" />}
      </span>
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-center gap-2 text-[15px] font-medium text-text">
          <span className="truncate">{prd.name}</span>
          <VersionChip version={prd.version} />
        </p>
        <p className="text-[13px] text-muted">
          {approved ? "Plan approved" : "Plan ready for review"}
          {prd.team ? ` · ${teamSummary(prd)}` : null}
        </p>
      </div>
      <Button variant="secondary" size="sm" onClick={onOpen}>
        View plan
      </Button>
    </div>
  );
}
