"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { PasswordField, useHydrated, validateEmail } from "@/components/studio/auth-fields";
import { AuthLayout, authHeading } from "@/components/studio/auth-art";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { safeNext, withNext } from "@/lib/api";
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
    <AuthLayout>
      <h1 className={authHeading}>
        Welcome <em>back.</em>
      </h1>
      <p className="mt-2.5 mb-8 text-[15.5px] text-muted">Sign in to see what your team did while you were away.</p>
      <form aria-label="Sign in" data-hydrated={hydrated || undefined} noValidate onSubmit={submit} className="flex flex-col gap-4">
        <div>
          <label htmlFor="email" className="mb-1.5 block text-[13px] font-semibold text-text">Email</label>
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
        <PasswordField value={password} onChange={setPassword} error={errors.password} autoComplete="current-password" />
        {errors.form ? <FieldError id="form-error">{errors.form}</FieldError> : null}
        <Button type="submit" size="lg" disabled={busy} className="mt-1.5 w-full">Sign in</Button>
      </form>
      <p className="mt-6 text-center text-[14px] text-muted">
        New to Zerolag?{" "}
        <Link href={withNext("/sign-up", params.get("next"))} className="font-semibold text-text underline-offset-[3px] hover:underline">Join with your invite</Link>
      </p>
    </AuthLayout>
  );
}
