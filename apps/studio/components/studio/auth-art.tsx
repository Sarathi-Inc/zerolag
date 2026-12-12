import type { ReactNode } from "react";
import Link from "next/link";
import { Check, FlaskConical, Hand, Mail, ShieldCheck } from "lucide-react";
import { ChittanshMark } from "@/components/landing/chittansh-mark";
import { CHITTANSH_URL, ExternalLink } from "@/components/landing/links";
import { cn } from "@/lib/utils";
import { Logo } from "./logo";

/** Generic example lines: an illustration of a morning in Zerolag, never real data. */
const AWAY = [
  { icon: Mail, text: "An AI employee answered 7 customer emails", ok: false },
  { icon: Hand, text: "A quote waits for your OK because it has prices", ok: false },
  { icon: FlaskConical, text: "Saved tests: 18 of 18 pass", ok: true },
  { icon: ShieldCheck, text: "Nothing changed without your OK", ok: true },
];

const PROMISES = ["Every change tested", "Versioned", "Undo any time"];

/** The deep-ink panel beside the sign-in and sign-up forms. Hidden below 900px. */
export function AuthArt() {
  return (
    <aside
      data-testid="auth-panel"
      aria-label="What your team did overnight (example)"
      className="relative hidden flex-col justify-center gap-[34px] overflow-hidden bg-deep px-[clamp(32px,5vw,72px)] py-14 text-deep-fg min-[900px]:flex"
    >
      {/* dot field, fading out from the top right */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 bg-[radial-gradient(color-mix(in_srgb,var(--deep-muted)_16%,transparent)_1px,transparent_1.2px)] bg-size-[22px_22px] mask-[radial-gradient(80%_70%_at_70%_30%,black,transparent)]"
      />
      {/* indigo glow */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -top-40 -right-40 size-[520px] rounded-full bg-[radial-gradient(closest-side,color-mix(in_srgb,var(--deep-accent)_45%,transparent),transparent)]"
      />
      <p className="relative font-mono text-[12px] font-medium tracking-[0.08em] text-deep-muted uppercase">
        Overnight, in an example workspace
      </p>
      <h2 className="relative max-w-[15ch] text-[clamp(34px,3.6vw,52px)] leading-[1.04] font-bold tracking-[-0.045em] [&_em]:text-deep-accent">
        Work you can hand over and <em>stop checking.</em>
      </h2>
      <div className="relative grid max-w-[520px] gap-0.5 rounded-[22px] bg-deep-fg/[0.05] p-2 shadow-[0_0_0_1px_var(--deep-line),0_30px_80px_-30px_rgb(0_0_0/0.6)] backdrop-blur-sm">
        <div className="flex items-center justify-between px-3 pt-2.5 pb-2 font-mono text-[12px] font-medium text-deep-muted">
          <span>While you were away</span>
          <span>{AWAY.length} updates</span>
        </div>
        <ul>
          {AWAY.map(({ icon: Icon, text, ok }, i) => (
            <li
              key={text}
              style={{ animationDelay: `${i * 80}ms` }}
              className="grid grid-cols-[32px_minmax(0,1fr)] items-center gap-3 rounded-[14px] px-3 py-[11px] text-[14px] leading-[1.4] hover:bg-deep-fg/[0.04] motion-safe:animate-[zl-rise_.6s_cubic-bezier(.2,.7,.2,1)_backwards]"
            >
              <span
                aria-hidden="true"
                className={cn(
                  "grid size-8 place-items-center rounded-[10px]",
                  ok ? "bg-deep-ok/15 text-deep-ok" : "bg-deep-accent/15 text-deep-accent",
                )}
              >
                <Icon className="size-4" />
              </span>
              <p>{text}</p>
            </li>
          ))}
        </ul>
      </div>
      <ul className="relative flex flex-wrap gap-2" aria-label="Promises">
        {PROMISES.map((p) => (
          <li
            key={p}
            className="inline-flex h-8 items-center gap-2 rounded-full px-3.5 text-[13px] font-semibold text-deep-fg shadow-[inset_0_0_0_1px_var(--deep-line)]"
          >
            <Check className="size-3.5 text-deep-ok" strokeWidth={2.5} aria-hidden="true" />
            {p}
          </li>
        ))}
      </ul>
    </aside>
  );
}

/** The maker's credit at the bottom of the auth pages. */
function AuthCredit() {
  return (
    <ExternalLink
      href={CHITTANSH_URL}
      className="inline-flex items-center gap-[9px] self-start rounded-md text-[13px] font-semibold text-muted outline-none transition-colors hover:text-text focus-visible:ring-2 focus-visible:ring-primary [&_.pc]:fill-saffron [&_.ring]:fill-primary [&_svg]:size-[18px] [&_svg]:shrink-0"
    >
      <ChittanshMark />A Chittansh AI project
    </ExternalLink>
  );
}

/** Sign-in and sign-up: the form on paper (left), the deep-ink panel (right). */
export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="grid min-h-dvh flex-1 min-[900px]:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)]">
      <main className="flex flex-col justify-between gap-10 py-7 pr-5 pl-[max(20px,env(safe-area-inset-left,0px))] md:pr-8 md:pl-[max(32px,env(safe-area-inset-left,0px))]">
        <Link href="/" aria-label="Zerolag" className="w-fit rounded-md outline-none focus-visible:ring-2 focus-visible:ring-primary">
          <Logo />
        </Link>
        <div className="mx-auto w-full max-w-[392px]">{children}</div>
        <AuthCredit />
      </main>
      <AuthArt />
    </div>
  );
}

/** The shared look of the auth pages' headline: `<em>` turns serif and indigo. */
export const authHeading = "text-[32px] leading-[1.08] font-bold tracking-[-0.04em] text-balance text-text lg:text-[42px]";
