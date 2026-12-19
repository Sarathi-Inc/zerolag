import Link from "next/link";
import type { ReactNode } from "react";
import { LogoMark } from "@/components/studio/logo";
import { DOCS_NAV } from "@/lib/docs";

/** The public docs header: Zerolag, the four docs pages and Sign in. No session needed. */
export function DocsHeader() {
  return (
    <header className="sticky top-0 z-10 border-b border-border bg-background/90 backdrop-blur">
      <div className="mx-auto flex w-full max-w-[1040px] flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3 sm:px-6">
        <Link href="/" className="inline-flex items-center gap-2 text-[17px] font-semibold tracking-tight text-text" aria-label="Zerolag home">
          <LogoMark variant="bare" className="size-[24px]" />
          Zerolag
        </Link>
        <nav aria-label="Docs" className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[14px]">
          {DOCS_NAV.map((l) => (
            <Link key={l.href} href={l.href} className="text-muted hover:text-text">
              {l.label}
            </Link>
          ))}
        </nav>
        <Link href="/sign-in" className="ml-auto text-[14px] font-medium text-text hover:underline">
          Sign in
        </Link>
      </div>
    </header>
  );
}

/** A docs page's title and lead. */
export function DocsTitle({ title, lead }: { title: string; lead: ReactNode }) {
  return (
    <div className="flex flex-col gap-3">
      <h1 className="font-serif text-[34px] leading-tight tracking-tight text-text sm:text-[40px]">{title}</h1>
      <p className="max-w-[680px] text-[16px] leading-relaxed text-muted">{lead}</p>
    </div>
  );
}

/** One section: an h2 and its body. */
export function DocsSection({ title, id, children }: { title: string; id?: string; children: ReactNode }) {
  return (
    <section id={id} aria-label={title} className="flex flex-col gap-3 border-t border-border pt-8">
      <h2 className="text-[20px] font-semibold tracking-tight text-text">{title}</h2>
      <div className="flex max-w-[720px] flex-col gap-3 text-[15px] leading-relaxed text-muted [&_strong]:font-semibold [&_strong]:text-text">
        {children}
      </div>
    </section>
  );
}

export function Code({ children }: { children: ReactNode }) {
  return <code className="rounded bg-surface-muted px-1 py-0.5 font-mono text-[13px] text-text">{children}</code>;
}

export function TextLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="font-medium text-primary-ink underline underline-offset-4 hover:text-text">
      {children}
    </Link>
  );
}
