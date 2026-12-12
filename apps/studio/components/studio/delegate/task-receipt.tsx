import { CircleCheck } from "lucide-react";
import { finishedIn } from "@/lib/delegate";

/** The "done" band after the result: how long it took, its steps, its sources, its spend. */
export function TaskReceipt({ receipt }: { receipt: { seconds: number; steps: number; sources: number; spent: string } }) {
  return (
    <div
      role="status"
      className="relative grid grid-cols-1 items-center gap-3.5 overflow-hidden rounded-card bg-deep px-6 py-[22px] text-deep-fg motion-safe:animate-[zl-rise_.5s_ease] sm:grid-cols-[auto_minmax(0,1fr)] sm:gap-5"
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -top-[220px] -left-[200px] size-[420px] rounded-full"
        style={{ background: "radial-gradient(closest-side, rgb(69 209 168 / 0.22), transparent)" }}
      />
      <CircleCheck className="relative size-12 text-deep-ok" strokeWidth={1.5} aria-hidden="true" />
      <div className="relative">
        <p className="font-mono text-[12.5px] font-medium text-deep-muted">Done</p>
        <strong className="mt-1 block text-[24px] font-bold tracking-[-0.035em]">
          Finished in {finishedIn(receipt.seconds)}
        </strong>
        <dl className="mt-2.5 flex flex-wrap gap-x-[22px] gap-y-1.5 text-[13px]">
          <div className="flex gap-1.5">
            <dt className="text-deep-muted">Steps</dt>
            <dd className="font-mono font-semibold">{receipt.steps}</dd>
          </div>
          <div className="flex gap-1.5">
            <dt className="text-deep-muted">Sources</dt>
            <dd className="font-mono font-semibold">{receipt.sources}</dd>
          </div>
          <div className="flex gap-1.5">
            <dt className="text-deep-muted">Model spend</dt>
            <dd className="font-mono font-semibold">{receipt.spent}</dd>
          </div>
        </dl>
      </div>
    </div>
  );
}
