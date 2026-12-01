import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { Button } from "@/components/ui/button";

export function PricingNote() {
  return (
    <section id="pricing" aria-labelledby="pricing-title" className="mx-auto w-full max-w-[1200px] scroll-mt-20 px-4 pb-24 md:px-6 lg:px-8">
      <div className="zl-grain relative overflow-hidden rounded-[24px] ring-1 ring-white/10 bg-[radial-gradient(80%_120%_at_100%_100%,color-mix(in_srgb,var(--primary)_45%,transparent),transparent_60%)] bg-deep px-8 py-12 text-deep-text md:px-12 md:py-16">
        <div className="relative flex flex-col items-start gap-8 md:flex-row md:items-end md:justify-between">
          <div className="max-w-[560px]">
            <h2 id="pricing-title" className="font-serif text-[36px] leading-[1.08] tracking-[-0.02em] md:text-[48px]">
              Free during the preview
            </h2>
            <p className="mt-4 text-[16px] leading-7 text-deep-muted">
              Create and test AI employees while we build. Pricing will be shared before it changes.
            </p>
          </div>
          <Button size="lg" asChild className="bg-white text-[#221c4e] hover:bg-white/90">
            <Link href="/sign-up">
              Get started <ArrowRight aria-hidden="true" />
            </Link>
          </Button>
        </div>
      </div>
    </section>
  );
}
