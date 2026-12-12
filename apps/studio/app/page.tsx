import type { Metadata } from "next";
import "@/components/landing/landing.css";
import { landingFontVariables } from "@/components/landing/fonts";
import { ParentStrip } from "@/components/landing/parent-strip";
import { SiteNav } from "@/components/landing/site-nav";
import { Hero } from "@/components/landing/hero";
import { Ladder } from "@/components/landing/ladder";
import { LearningLoop } from "@/components/landing/learning-loop";
import { Promises } from "@/components/landing/promises";
import { Compare } from "@/components/landing/compare";
import { Ownership } from "@/components/landing/ownership";
import { Questions } from "@/components/landing/questions";
import { Closing } from "@/components/landing/closing";
import { SiteFooter } from "@/components/landing/site-footer";
import { ScrollReveal } from "@/components/landing/scroll-reveal";
import { PointerEffects } from "@/components/landing/pointer-effects";

export const metadata: Metadata = {
  title: "Zerolag",
  description: "Work you can hand over and stop checking. Self-evolving AI employees, a Chittansh AI project.",
};

export default function Landing() {
  return (
    <div className={`zl-landing ${landingFontVariables}`}>
      <ParentStrip />
      <SiteNav />
      <main id="top">
        <Hero />
        <Ladder />
        <LearningLoop />
        <Promises />
        <Compare />
        <Ownership />
        <Questions />
        <Closing />
      </main>
      <SiteFooter />
      <ScrollReveal />
      <PointerEffects />
    </div>
  );
}
