import { str, type Msg } from "@/lib/assistant";

/** Delegate's clarifying question, in deep ink like an OK: the person answers it in the box
 *  below, and the task carries on. */
export function TaskQuestion({ msg }: { msg: Msg }) {
  return (
    <section
      aria-label="Delegate asks"
      className="relative overflow-hidden rounded-card bg-deep p-4 text-deep-fg motion-safe:animate-[zl-rise_.5s_ease] sm:p-6"
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -top-[170px] -right-[140px] size-[360px] rounded-full"
        style={{ background: "radial-gradient(closest-side, rgb(59 48 230 / 0.5), transparent)" }}
      />
      <div className="relative">
        <p className="font-mono text-[12.5px] font-medium text-deep-muted">Delegate asks</p>
        {/* Plain text on purpose: ask_person collapses whitespace, so there's no markup to render. */}
        <p className="mt-3 text-[17px] leading-snug font-semibold tracking-[-0.01em] break-words whitespace-pre-wrap">
          {str(msg.body.text)}
        </p>
        <p className="mt-3 text-[13px] text-deep-muted">Answer below, and it carries on.</p>
      </div>
    </section>
  );
}
