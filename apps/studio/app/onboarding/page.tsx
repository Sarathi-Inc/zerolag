"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { safeNext } from "@/lib/api";
import { ArrowRight } from "lucide-react";
import { Logo } from "@/components/studio/logo";
import { FieldError } from "@/components/studio/field-error";
import { WaveMotif } from "@/components/studio/wave-motif";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useStudio } from "@/lib/store";

export default function OnboardingPage() {
  return (
    <Suspense>
      <Onboarding />
    </Suspense>
  );
}

function Onboarding() {
  const router = useRouter();
  const params = useSearchParams();
  const setWorkspaceName = useStudio((s) => s.setWorkspaceName);
  const [name, setName] = useState("");
  const [error, setError] = useState<string>();

  function createWorkspace(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) {
      setError("Enter a workspace name");
      return;
    }
    setWorkspaceName(name.trim());
    setError(undefined);
    // Straight to Home (the first AI employee starts from New agent, with nothing pre-filled),
    // or back to the invite link they arrived from.
    router.push(safeNext(params.get("next"), "/home"));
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
          <Button type="submit" className="w-full">
            Create workspace <ArrowRight />
          </Button>
        </form>
      </main>
    </div>
  );
}
