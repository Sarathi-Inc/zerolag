import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { AppPreview } from "./app-preview";
import { DeployPreview } from "./deploy-preview";
import { DemoDialog } from "./demo-dialog";

export function Hero() {
  return (
    <section className="relative z-10 mx-auto w-full max-w-[1200px] px-4 pt-14 md:px-6 md:pt-20 lg:px-8">
      <span className="inline-flex items-center gap-2 rounded-full border border-border bg-surface/70 py-1 pr-3 pl-2 text-[13px] font-medium text-muted shadow-[0_1px_2px_rgb(31_32_39/0.04)] backdrop-blur">
        <span className="relative flex size-4 items-center justify-center" aria-hidden="true">
          <span className="absolute size-4 rounded-full bg-success/20" />
          <span className="size-1.5 rounded-full bg-success" />
        </span>
        Build • Automate • Deploy
      </span>

      <h1 className="mt-7 font-serif text-[44px] leading-[1.02] tracking-[-0.035em] text-text sm:text-[60px] lg:text-[72px] xl:text-[88px]">
        Build, customize and deploy{" "}
        <br className="hidden lg:block" />
        AI employees in minutes
      </h1>

      <div className="mt-8 flex flex-col gap-7 md:flex-row md:items-end md:justify-between">
        <p className="max-w-[470px] text-[17px] leading-7 text-muted">
          A conversational platform to create intelligent employees with knowledge, tools, browser use, memory and scheduling.
        </p>
        <div className="flex flex-wrap gap-3">
          <Button size="lg" asChild className="shadow-[0_8px_20px_-8px_var(--primary-solid),inset_0_1px_0_rgb(255_255_255/0.2)]">
            <Link href="/sign-up">
              Get started free <ArrowRight aria-hidden="true" />
            </Link>
          </Button>
          <DemoDialog />
        </div>
      </div>

      <div className="relative mt-16 md:mt-20">
        {/* Light behind the stage: a wide violet bloom, fading out before the next section. */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -inset-x-40 -top-24 -bottom-24 bg-[radial-gradient(50%_55%_at_50%_45%,color-mix(in_srgb,var(--primary)_24%,transparent),transparent)]"
        />
        <div className="relative flex justify-center lg:block lg:h-[calc(520px*0.8+64px)] xl:h-[calc(520px*0.98+72px)]">
          <div className="hidden lg:absolute lg:top-0 lg:left-0 lg:block xl:left-8">
            <AppPreview />
          </div>
          <div className="lg:absolute lg:-right-2 lg:bottom-0">
            <DeployPreview />
          </div>
        </div>
      </div>
    </section>
  );
}
