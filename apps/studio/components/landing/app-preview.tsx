import { ArrowLeft, ArrowRight, ArrowUp, Blocks, Bot, ChevronDown, Headset, LayoutTemplate, Plus, Settings, BarChart3 } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { LogoMark } from "@/components/studio/logo";
import { Message } from "@/components/studio/message";
import { ChecklistSummary } from "@/components/studio/checklist-summary";
import { cn } from "@/lib/utils";

function Item({ icon: Icon, label, active }: { icon: LucideIcon; label: string; active?: boolean }) {
  return (
    <div
      className={cn(
        "flex h-10 items-center gap-3 rounded-button px-3 text-[15px] font-medium",
        active ? "bg-primary-soft text-primary-ink" : "text-text",
      )}
    >
      <Icon className="size-[18px]" />
      {label}
    </div>
  );
}

/**
 * Decorative, non-interactive preview of the app. Built from the real chat components and the
 * sidebar's classes, drawn at full size and scaled down with CSS.
 */
export function AppPreview() {
  return (
    <div
      data-testid="app-preview"
      aria-hidden="true"
      // React 19 forwards the boolean attribute
      inert
      className="zl-step relative hidden select-none lg:block [--s:0.8] xl:[--s:0.98]"
      style={{ width: "calc(800px * var(--s))", height: "calc(520px * var(--s))" }}
    >
      <div
        className="absolute top-0 left-0 flex h-[520px] w-[800px] origin-top-left overflow-hidden rounded-[20px] border border-border bg-surface shadow-stage ring-1 ring-white/60 dark:ring-white/5"
        style={{ transform: "scale(var(--s))" }}
      >
        <div className="flex w-[240px] shrink-0 flex-col gap-1 border-r border-border bg-surface p-3">
          <div className="flex h-12 items-center gap-2.5 px-2">
            <LogoMark />
            <span className="text-[16px] font-semibold tracking-[-0.025em] text-text">Zerolag</span>
          </div>
          <div className="mb-2 flex h-10 items-center justify-between rounded-button border border-border px-3 text-[13px] text-text">
            Acme workspace <ChevronDown className="size-4 text-muted" />
          </div>
          <Item icon={Plus} label="New agent" active />
          <Item icon={Bot} label="Agents" />
          <Item icon={LayoutTemplate} label="Templates" />
          <Item icon={Blocks} label="Integrations" />
          <div className="my-2 h-px bg-border" />
          <Item icon={BarChart3} label="Usage" />
          <Item icon={Settings} label="Settings" />
          <div className="mt-auto flex h-12 items-center justify-between rounded-button px-2 text-[13px] text-text">
            <span className="flex items-center gap-2">
              <span className="flex size-7 items-center justify-center rounded-full bg-primary-soft text-xs font-semibold text-primary-ink">A</span>
              Alex Kim
            </span>
            <ChevronDown className="size-4 text-muted" />
          </div>
        </div>
        <div className="flex min-w-0 flex-1 flex-col bg-background">
          <div className="flex h-14 items-center gap-3 border-b border-border px-5 text-[15px] font-semibold text-text">
            <ArrowLeft className="size-4" /> New agent
          </div>
          <div className="flex flex-1 flex-col gap-5 overflow-hidden p-5">
            <div className="zl-step [--d:250ms]">
            <Message role="user">
              Build a customer support agent that can answer questions using our documentation, check order status and
              escalate complex issues.
            </Message>
            </div>
            <div className="zl-step [--d:650ms]">
            <Message role="assistant">
              <p>I can build that for you. Here&apos;s the plan:</p>
              <ChecklistSummary
                items={[
                  "Set up knowledge from your documentation",
                  "Connect to your order system",
                  "Define escalation workflow",
                  "Configure behavior and guardrails",
                ]}
              />
              <div className="zl-step flex w-fit items-center gap-3 rounded-card border border-border bg-surface px-4 py-3 [--d:1150ms]">
                <Headset className="size-5 text-primary" />
                <span className="text-[15px] font-semibold text-text">Customer Support Agent</span>
                <span className="inline-flex items-center gap-1.5 rounded-full bg-surface-muted px-2.5 py-1 text-xs font-medium text-text">
                  <span className="size-1.5 rounded-full bg-success" />
                  Ready
                </span>
                <span className="ml-4 inline-flex h-8 items-center gap-2 rounded-button bg-primary-solid px-3 text-[13px] font-medium text-primary-foreground">
                  View agent <ArrowRight className="size-3.5" />
                </span>
              </div>
            </Message>
            </div>
          </div>
          <div className="mx-5 mb-5 flex h-12 items-center gap-3 rounded-input border border-border bg-surface px-3 text-[15px] text-muted">
            <Plus className="size-4" />
            <span className="flex-1">Message Zerolag...</span>
            <span className="flex size-8 items-center justify-center rounded-button bg-primary-solid text-primary-foreground">
              <ArrowUp className="size-4" />
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
