"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { PasswordField, useHydrated, validateEmail } from "@/components/studio/auth-fields";
import { AuthSplit, OrDivider, ProviderButtons } from "@/components/studio/auth-split";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { safeNext } from "@/lib/api";
import { authMessage, signIn } from "@/lib/data/auth";

export default function SignInPage() {
  return (
    <Suspense>
      <SignInForm />
    </Suspense>
  );
}

function SignInForm() {
  const router = useRouter();
  const params = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<{ email?: string; password?: string; form?: string }>({});
  const [busy, setBusy] = useState(false);
  // lets e2e tests wait until React owns the inputs (typing earlier gets wiped)
  const hydrated = useHydrated();

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const next: typeof errors = {};
    next.email = validateEmail(email);
    if (!password) next.password = "Enter your password";
    setErrors(next);
    if (next.email || next.password) return;
    setBusy(true);
    try {
      await signIn(email.trim(), password);
      router.push(safeNext(params.get("next"), "/home"));
    } catch (err) {
      setErrors({ form: authMessage(err) });
      setBusy(false);
    }
  }

  return (
    <AuthSplit
      headline="Build AI agents that work for you"
      ticks={[
        "Connect your knowledge",
        "Use tools and browse the web",
        "Automate with schedules",
        "Deploy in minutes",
      ]}
    >
      <h1 className="text-[28px] leading-tight font-semibold text-balance text-text">Welcome back</h1>
      <p className="mt-1 mb-6 text-[15px] text-muted">Sign in to your Zerolag Agent Studio account</p>
      <ProviderButtons />
      <div className="my-5">
        <OrDivider />
      </div>
      <form aria-label="Sign in" data-hydrated={hydrated || undefined} noValidate onSubmit={submit} className="flex flex-col gap-4">
        <div>
          <label htmlFor="email" className="mb-1.5 block text-[13px] font-medium text-text">Email</label>
          <Input
            id="email"
            type="email"
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            aria-invalid={!!errors.email}
            aria-describedby={errors.email ? "email-error" : undefined}
            placeholder="you@company.com"
          />
          {errors.email ? <FieldError id="email-error">{errors.email}</FieldError> : null}
        </div>
        <PasswordField
          value={password}
          onChange={setPassword}
          error={errors.password}
          autoComplete="current-password"
          below={
            <div className="mt-2 text-right">
              <Link href="#" className="text-[13px] font-medium text-primary-ink hover:underline">Forgot password?</Link>
            </div>
          }
        />
        {errors.form ? <FieldError id="form-error">{errors.form}</FieldError> : null}
        <Button type="submit" disabled={busy} className="w-full">Sign in</Button>
      </form>
      <p className="mt-6 text-center text-[13px] text-muted">
        Don&apos;t have an account?{" "}
        <Link href="/sign-up" className="font-medium text-primary-ink hover:underline">Sign up</Link>
      </p>
    </AuthSplit>
  );
}
