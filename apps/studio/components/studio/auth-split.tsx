import type { ReactNode } from "react";
import Link from "next/link";
import { Check, GitBranch } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Logo } from "./logo";
import { WaveMotif } from "./wave-motif";

function GoogleMark() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" aria-hidden="true" className="size-4">
      <path d="M20 12a8 8 0 1 1-2.4-5.7" />
      <path d="M12 12h8" />
    </svg>
  );
}

export function AuthSplit({
  headline,
  ticks,
  children,
}: {
  headline: string;
  ticks: string[];
  children: ReactNode;
}) {
  return (
    <div className="grid min-h-screen flex-1 md:grid-cols-[5fr_6fr]">
      <aside
        data-testid="auth-panel"
        className="relative hidden flex-col justify-between overflow-hidden bg-primary-soft p-8 md:flex lg:p-12"
      >
        <Link href="/" className="relative z-10 w-fit">
          <Logo />
        </Link>
        <WaveMotif
          className="pointer-events-none absolute inset-x-0 top-[18%] h-[45%] w-full"
          style={{ maskImage: "linear-gradient(to bottom, transparent, black 20%, black 55%, transparent)" }}
        />
        <div className="relative z-10">
          <p className="text-[28px] leading-tight font-semibold text-balance text-text lg:text-4xl">{headline}</p>
          <ul className="mt-6 flex flex-col gap-3 text-[15px] text-text">
            {ticks.map((t) => (
              <li key={t} className="flex items-center gap-2.5">
                <Check className="size-4 shrink-0 text-primary" strokeWidth={2.5} aria-hidden="true" />
                {t}
              </li>
            ))}
          </ul>
        </div>
      </aside>
      <main className="flex flex-col items-center justify-center gap-8 px-6 py-10">
        <Link href="/" className="md:hidden">
          <Logo />
        </Link>
        <div className="w-full max-w-[400px]">{children}</div>
      </main>
    </div>
  );
}

export function ProviderButtons({ onSelect }: { onSelect: () => void }) {
  return (
    <div className="flex flex-col gap-3">
      <Button type="button" variant="secondary" onClick={onSelect} className="w-full">
        <GoogleMark />
        Continue with Google
      </Button>
      <Button type="button" variant="secondary" onClick={onSelect} className="w-full">
        <GitBranch />
        Continue with GitHub
      </Button>
    </div>
  );
}

export function OrDivider() {
  return (
    <div className="flex items-center gap-3 text-[13px] text-muted" role="separator" aria-label="or">
      <span className="h-px flex-1 bg-border" />
      or
      <span className="h-px flex-1 bg-border" />
    </div>
  );
}

export function FieldError({ id, message }: { id: string; message?: string }) {
  return message ? (
    <p id={id} className="mt-1.5 text-[13px] text-danger">
      {message}
    </p>
  ) : null;
}
