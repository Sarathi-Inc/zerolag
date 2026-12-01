import { SiteNav } from "@/components/landing/site-nav";
import { Hero } from "@/components/landing/hero";
import { CapabilityStrip } from "@/components/landing/capability-strip";
import { HowItWorks } from "@/components/landing/how-it-works";
import { RunsOnItsOwn } from "@/components/landing/runs-on-its-own";
import { PricingNote } from "@/components/landing/pricing-note";
import { SiteFooter } from "@/components/landing/site-footer";

export default function Landing() {
  return (
    <div className="relative flex min-h-screen flex-col overflow-x-clip bg-background">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 top-0 h-[900px] bg-gradient-to-b from-primary-soft/80 via-primary-soft/25 to-transparent"
      />
      <SiteNav />
      <main className="relative flex-1">
        <Hero />
        <CapabilityStrip />
        <RunsOnItsOwn />
        <HowItWorks />
        <PricingNote />
      </main>
      <SiteFooter />
    </div>
  );
}
