import { ApprovalCard } from "@/components/studio/approvals/approval-card";

/** An OK the task waits for, in deep ink: the approval card itself decides it. */
export function TaskAsk({ approvalId }: { approvalId: string }) {
  return (
    <section
      aria-label="Needs your OK"
      className="relative overflow-hidden rounded-card bg-deep p-4 text-deep-fg motion-safe:animate-[zl-rise_.5s_ease] sm:p-6"
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -top-[170px] -right-[140px] size-[360px] rounded-full"
        style={{ background: "radial-gradient(closest-side, rgb(59 48 230 / 0.5), transparent)" }}
      />
      <div className="relative">
        <p className="font-mono text-[12.5px] font-medium text-deep-muted">Needs your OK</p>
        <div className="mt-3 text-text">
          <ApprovalCard id={approvalId} compact />
        </div>
      </div>
    </section>
  );
}
