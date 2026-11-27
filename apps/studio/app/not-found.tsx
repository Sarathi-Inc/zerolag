import Link from "next/link";
import { Compass } from "lucide-react";
import { Logo } from "@/components/studio/logo";
import { buttonVariants } from "@/components/ui/button";

export default function NotFound() {
  return (
    <main className="mx-auto flex w-full max-w-xl flex-1 flex-col items-center justify-center gap-8 p-6">
      <Logo />
      <div className="text-center">
        <Compass className="mx-auto mb-4 size-8 text-primary" aria-hidden="true" />
        <h1 className="text-[28px] leading-tight font-semibold text-text md:text-4xl">We couldn&apos;t find that page</h1>
        <p className="mt-2 text-[15px] text-muted">The link may be broken, or the page may have moved.</p>
        <Link href="/home" className={`${buttonVariants()} mt-6`}>Back to home</Link>
      </div>
    </main>
  );
}
