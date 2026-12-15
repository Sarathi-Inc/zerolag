"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { KeyRound } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { withNext } from "@/lib/api";
import { PasswordField, useHydrated, validateEmail } from "@/components/studio/auth-fields";
import { AuthLayout, authHeading } from "@/components/studio/auth-art";
import { BOOK_A_CALL_URL, ExternalLink } from "@/components/landing/links";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { authMessage, signUp } from "@/lib/data/auth";
import { useStudio } from "@/lib/store";

export default function SignUpPage() {
  return (
    <Suspense>
      <SignUpForm />
    </Suspense>
  );
}

function SignUpForm() {
  const router = useRouter();
  const params = useSearchParams();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<{ name?: string; email?: string; password?: string; form?: string }>({});
  const [busy, setBusy] = useState(false);
  // lets e2e tests wait until React owns the inputs (typing earlier gets wiped)
  const hydrated = useHydrated();
  const setFullName = useStudio((s) => s.setFullName);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const next: typeof errors = {};
    if (!name.trim()) next.name = "Enter your name";
    next.email = validateEmail(email);
    if (!password) next.password = "Enter a password";
    else if (password.length < 8) next.password = "Use at least 8 characters";
    setErrors(next);
    if (next.name || next.email || next.password) return;
    setBusy(true);
    try {
      const created = await signUp(email.trim(), password);
      setFullName(created.id, name.trim());
      router.push(withNext("/onboarding", params.get("next")));
    } catch (err) {
      setErrors({ form: authMessage(err) });
      setBusy(false);
    }
  }

  return (
    <AuthLayout>
      <h1 className={authHeading}>
        Join the <em>preview.</em>
      </h1>
      <p className="mt-2.5 mb-8 text-[15.5px] text-muted">Use the email address your invite went to.</p>
      <form aria-label="Create account" data-hydrated={hydrated || undefined} noValidate onSubmit={submit} className="flex flex-col gap-4">
        <div>
          <label htmlFor="name" className="mb-1.5 block text-[13px] font-semibold text-text">Full name</label>
          <Input
            id="name"
            autoComplete="name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            aria-invalid={!!errors.name}
            aria-describedby={errors.name ? "name-error" : undefined}
          />
          {errors.name ? <FieldError id="name-error">{errors.name}</FieldError> : null}
        </div>
        <div>
          <label htmlFor="email" className="mb-1.5 block text-[13px] font-semibold text-text">Work email</label>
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
        <PasswordField value={password} onChange={setPassword} error={errors.password} autoComplete="new-password" />
        {errors.form ? <FieldError id="form-error">{errors.form}</FieldError> : null}
        <Button type="submit" size="lg" disabled={busy} className="mt-1.5 w-full">Create account</Button>
      </form>
      <div className="mt-6 flex gap-3 rounded-2xl bg-primary-soft px-4 py-3.5 text-[13.5px] leading-normal text-text">
        <KeyRound className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
        <p>
          Zerolag is invite-only for now. No invite?{" "}
          <ExternalLink href={BOOK_A_CALL_URL} className="font-semibold text-primary-ink underline underline-offset-[3px]">
            Book a call with the founders
          </ExternalLink>
          .
        </p>
      </div>
      <p className="mt-4 text-center text-[13px] text-muted">
        By creating an account, you agree to our{" "}
        <Link href="#" className="font-medium text-primary-ink hover:underline">Terms of Service</Link> and{" "}
        <Link href="#" className="font-medium text-primary-ink hover:underline">Privacy Policy</Link>.
      </p>
      <p className="mt-6 text-center text-[14px] text-muted">
        Already have an account?{" "}
        <Link href={withNext("/sign-in", params.get("next"))} className="font-semibold text-text underline-offset-[3px] hover:underline">Sign in</Link>
      </p>
    </AuthLayout>
  );
}
