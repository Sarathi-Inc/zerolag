import Link from "next/link";
import { ArrowRight, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { AppPreview } from "./app-preview";
import { DemoDialog } from "./demo-dialog";

export function Hero() {
  return (
    <section className="relative z-10 mx-auto grid w-full max-w-[1200px] items-center gap-12 px-4 pt-8 pb-16 md:px-6 md:pt-12 lg:grid-cols-[minmax(0,1fr)_auto] lg:gap-10 lg:px-8">
      <div className="flex flex-col items-start gap-6">
        <span className="inline-flex items-center gap-2 rounded-full border border-border bg-surface px-3.5 py-1.5 text-[13px] font-medium text-text">
          <Sparkles className="size-4 text-primary" aria-hidden="true" />
          Build • Automate • Deploy
        </span>
        <h1 className="text-[40px] leading-[1.08] font-semibold tracking-tight text-text md:text-5xl xl:text-[56px]">
          Build, customize and deploy <span className="text-primary-solid">AI employees</span> in minutes
        </h1>
        <p className="max-w-[540px] text-lg leading-7 text-muted">
          A conversational platform to create intelligent employees with knowledge, tools, browser use, memory and scheduling.
        </p>
        <div className="flex flex-wrap gap-3">
          <Button size="lg" asChild>
            <Link href="/sign-up">
              Get started free <ArrowRight aria-hidden="true" />
            </Link>
          </Button>
          <DemoDialog />
        </div>
      </div>
      <AppPreview />
    </section>
  );
}
