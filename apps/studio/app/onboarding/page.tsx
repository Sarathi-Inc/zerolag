"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Bot, Headset, NotebookText, PenLine, Tags, ArrowRight } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Logo } from "@/components/studio/logo";
import { Stepper } from "@/components/studio/stepper";
import { FieldError } from "@/components/studio/field-error";
import { WaveMotif } from "@/components/studio/wave-motif";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { listTemplates } from "@/lib/data";
import type { Template } from "@/lib/data/types";
import { useStudio } from "@/lib/store";
import { cn } from "@/lib/utils";

const ICONS: Record<Template["icon"], LucideIcon> = {
  headset: Headset,
  pen: PenLine,
  tag: Tags,
  notes: NotebookText,
};

function slugify(name: string) {
  return name
    .toLowerCase()
    .replace(/['’]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

export default function OnboardingPage() {
  const setWorkspaceName = useStudio((s) => s.setWorkspaceName);
  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [error, setError] = useState<string>();
  const [templates, setTemplates] = useState<Template[]>([]);
  const [chosen, setChosen] = useState<string | null>(null);

  useEffect(() => {
    listTemplates().then(setTemplates);
  }, []);

  const [slugEdit, setSlugEdit] = useState<string | null>(null);
  const slug = slugEdit ?? slugify(name);
  const template = templates.find((t) => t.id === chosen);
  const href = template ? `/home?prompt=${encodeURIComponent(template.prompt)}` : "/home";

  function createWorkspace(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) {
      setError("Enter a workspace name");
      return;
    }
    setWorkspaceName(name.trim());
    setError(undefined);
    setStep(1);
  }

  return (
    <div className="relative flex min-h-screen flex-1 flex-col overflow-hidden">
      <WaveMotif className="pointer-events-none absolute inset-x-0 bottom-0 h-[40%] w-full" />
      <header className="relative z-10 p-6">
        <Link href="/" className="w-fit">
          <Logo />
        </Link>
      </header>
      <main className="relative z-10 mx-auto flex w-full max-w-[520px] flex-1 flex-col gap-10 px-6 pt-4 pb-16">
        <Stepper steps={["Workspace", "Use case", "Finish"]} current={step} />

        {step === 0 ? (
          <form noValidate onSubmit={createWorkspace} className="flex flex-col gap-5">
            <div className="text-center">
              <h1 className="text-[28px] leading-tight font-semibold text-balance text-text">Create your workspace</h1>
              <p className="mt-1 text-[15px] text-muted">Set up your workspace to start building AI employees.</p>
            </div>
            <div>
              <label htmlFor="ws-name" className="mb-1.5 block text-[13px] font-medium text-text">Workspace name</label>
              <Input
                id="ws-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Acme"
                aria-invalid={!!error}
                aria-describedby={error ? "ws-name-error" : undefined}
                autoComplete="organization"
              />
              {error ? <FieldError id="ws-name-error">{error}</FieldError> : null}
            </div>
            <div>
              <label htmlFor="ws-url" className="mb-1.5 block text-[13px] font-medium text-text">Workspace URL</label>
              <div className="flex h-10 items-stretch overflow-hidden rounded-input border border-input bg-surface focus-within:border-primary focus-within:ring-3 focus-within:ring-primary/30">
                <input
                  id="ws-url"
                  value={slug}
                  onChange={(e) => setSlugEdit(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-"))}
                  placeholder="your-workspace"
                  autoCapitalize="none"
                  spellCheck={false}
                  className="min-w-0 flex-1 bg-transparent px-2.5 text-[15px] text-text outline-none placeholder:text-muted"
                />
                <span className="flex items-center border-l border-border bg-surface-muted px-3 text-[15px] text-muted select-none">
                  .zerolag.app
                </span>
              </div>
            </div>
            <Button type="submit" className="w-full">
              Create workspace <ArrowRight />
            </Button>
          </form>
        ) : null}

        {step === 1 ? (
          <div className="flex flex-col gap-5">
            <div className="text-center">
              <h1 className="text-[28px] leading-tight font-semibold text-balance text-text">What will you build first?</h1>
              <p className="mt-1 text-[15px] text-muted">Pick a starting point. You can change it any time.</p>
            </div>
            <RadioGroup
              value={chosen ?? ""}
              onValueChange={setChosen}
              aria-label="Use case"
              className="grid gap-3 sm:grid-cols-2"
            >
              {templates.map((t) => {
                const Icon = ICONS[t.icon] ?? Bot;
                return (
                  <label
                    key={t.id}
                    className={cn(
                      "flex cursor-pointer items-start gap-3 rounded-card border bg-surface p-4 transition-colors has-focus-visible:ring-2 has-focus-visible:ring-primary",
                      chosen === t.id ? "border-primary bg-primary-soft" : "border-border hover:bg-surface-muted",
                    )}
                  >
                    <Icon className="mt-0.5 size-5 shrink-0 text-primary" aria-hidden="true" />
                    <span className="min-w-0 flex-1">
                      <span className="block text-[15px] font-medium text-text">{t.name}</span>
                      <span className="block text-[13px] text-muted">{t.description}</span>
                    </span>
                    <RadioGroupItem value={t.id} aria-label={t.name} />
                  </label>
                );
              })}
            </RadioGroup>
            <div className="flex items-center justify-between">
              <Button variant="tertiary" onClick={() => { setChosen(null); setStep(2); }}>Skip</Button>
              <Button disabled={!chosen} onClick={() => setStep(2)}>Continue</Button>
            </div>
          </div>
        ) : null}

        {step === 2 ? (
          <div className="flex flex-col gap-5">
            <div className="text-center">
              <h1 className="text-[28px] leading-tight font-semibold text-balance text-text">You&apos;re all set</h1>
              <p className="mt-1 text-[15px] text-muted">Your workspace is ready.</p>
            </div>
            <dl className="rounded-card border border-border bg-surface p-4 text-[15px]">
              <div className="flex justify-between gap-4 py-1.5">
                <dt className="text-muted">Workspace</dt>
                <dd className="font-medium text-text">{name.trim()}</dd>
              </div>
              <div className="flex justify-between gap-4 py-1.5">
                <dt className="text-muted">URL</dt>
                <dd className="font-medium text-text">{slug || "your-workspace"}.zerolag.app</dd>
              </div>
              <div className="flex justify-between gap-4 py-1.5">
                <dt className="text-muted">First AI employee</dt>
                <dd className="font-medium text-text">{template?.name ?? "Not chosen yet"}</dd>
              </div>
            </dl>
            <Link href={href} className="inline-flex h-10 items-center justify-center gap-2 rounded-button bg-primary-solid px-4 text-[15px] font-medium text-primary-foreground hover:bg-primary-solid-hover">
              Go to your workspace <ArrowRight className="size-4" />
            </Link>
          </div>
        ) : null}
      </main>
    </div>
  );
}
