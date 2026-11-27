import { SiteNav } from "@/components/landing/site-nav";
import { Hero } from "@/components/landing/hero";
import { CapabilityStrip } from "@/components/landing/capability-strip";
import { HowItWorks } from "@/components/landing/how-it-works";
import { PricingNote } from "@/components/landing/pricing-note";
import { SiteFooter } from "@/components/landing/site-footer";
import { WaveMotif } from "@/components/studio/wave-motif";

export default function Landing() {
  return (
    <div className="relative flex min-h-screen flex-col overflow-x-clip bg-background">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 top-0 h-[900px] bg-gradient-to-b from-primary-soft/60 to-transparent"
      />
      <SiteNav />
      <main className="relative flex-1">
        <div className="relative">
          <WaveMotif className="pointer-events-none absolute inset-x-0 bottom-0 h-[420px] w-full [mask-image:linear-gradient(to_bottom,transparent,black_35%,black_70%,transparent)]" />
          <Hero />
          <CapabilityStrip />
        </div>
        <HowItWorks />
        <PricingNote />
      </main>
      <SiteFooter />
    </div>
  );
}
