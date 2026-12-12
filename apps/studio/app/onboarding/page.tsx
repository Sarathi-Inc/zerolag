"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight } from "lucide-react";
import { Logo } from "@/components/studio/logo";
import { FieldError } from "@/components/studio/field-error";
import { WaveMotif } from "@/components/studio/wave-motif";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useStudio } from "@/lib/store";

function slugify(name: string) {
  return name
    .toLowerCase()
    .replace(/['’]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

export default function OnboardingPage() {
  const router = useRouter();
  const setWorkspaceName = useStudio((s) => s.setWorkspaceName);
  const [name, setName] = useState("");
  const [error, setError] = useState<string>();
  const [slugEdit, setSlugEdit] = useState<string | null>(null);
  const slug = slugEdit ?? slugify(name);

  function createWorkspace(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) {
      setError("Enter a workspace name");
      return;
    }
    setWorkspaceName(name.trim());
    setError(undefined);
    // Straight to Home: the first AI employee starts from New agent, with nothing pre-filled.
    router.push("/home");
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
      </main>
    </div>
  );
}
