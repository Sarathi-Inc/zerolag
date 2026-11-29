import Link from "next/link";
import { Button } from "@/components/ui/button";

export function PricingNote() {
  return (
    <section id="pricing" aria-labelledby="pricing-title" className="mx-auto w-full max-w-[1200px] scroll-mt-20 px-4 pb-20 md:px-6 lg:px-8">
      <div className="flex flex-col items-start gap-4 rounded-card border border-border bg-primary-soft p-8 md:flex-row md:items-center md:justify-between">
        <div>
          <h2 id="pricing-title" className="text-[28px] font-semibold text-text">Free during the preview</h2>
          <p className="mt-1 text-[15px] text-text">Create and test AI employees while we build. Pricing will be shared before it changes.</p>
        </div>
        <Button asChild>
          <Link href="/sign-up">Get started <span aria-hidden="true">→</span></Link>
        </Button>
      </div>
    </section>
  );
}
