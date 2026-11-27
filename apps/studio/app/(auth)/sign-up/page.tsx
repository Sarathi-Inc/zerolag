"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Eye, EyeOff } from "lucide-react";
import { AuthSplit, FieldError, OrDivider, ProviderButtons } from "@/components/studio/auth-split";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function SignUpPage() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [errors, setErrors] = useState<{ name?: string; email?: string; password?: string }>({});

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const next: typeof errors = {};
    if (!name.trim()) next.name = "Enter your name";
    if (!email.trim()) next.email = "Enter your email";
    else if (!EMAIL_RE.test(email.trim())) next.email = "Enter a valid email";
    if (!password) next.password = "Enter a password";
    else if (password.length < 8) next.password = "Use at least 8 characters";
    setErrors(next);
    if (!next.name && !next.email && !next.password) router.push("/onboarding");
  }

  return (
    <AuthSplit
      headline="Get started with zerolag Agent Studio"
      ticks={["Create your first agent in minutes", "No credit card required", "Free tier to explore"]}
    >
      <h1 className="text-[28px] leading-tight font-semibold text-text">Create your account</h1>
      <p className="mt-1 mb-6 text-[15px] text-muted">Start building AI agents today</p>
      <ProviderButtons onSelect={() => router.push("/onboarding")} />
      <div className="my-5">
        <OrDivider />
      </div>
      <form aria-label="Create account" noValidate onSubmit={submit} className="flex flex-col gap-4">
        <div>
          <label htmlFor="name" className="mb-1.5 block text-[13px] font-medium text-text">Full name</label>
          <Input
            id="name"
            autoComplete="name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            aria-invalid={!!errors.name}
            aria-describedby={errors.name ? "name-error" : undefined}
          />
          <FieldError id="name-error" message={errors.name} />
        </div>
        <div>
          <label htmlFor="email" className="mb-1.5 block text-[13px] font-medium text-text">Work email</label>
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
          <FieldError id="email-error" message={errors.email} />
        </div>
        <div>
          <label htmlFor="password" className="mb-1.5 block text-[13px] font-medium text-text">Password</label>
          <div className="relative">
            <Input
              id="password"
              type={show ? "text" : "password"}
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={!!errors.password}
              aria-describedby={errors.password ? "password-error" : undefined}
              className="pr-10"
            />
            <button
              type="button"
              onClick={() => setShow((s) => !s)}
              aria-label={show ? "Hide password" : "Show password"}
              className="absolute inset-y-0 right-0 flex w-10 items-center justify-center text-muted hover:text-text focus-visible:ring-2 focus-visible:ring-primary rounded-input outline-none"
            >
              {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
            </button>
          </div>
          <FieldError id="password-error" message={errors.password} />
        </div>
        <Button type="submit" className="w-full">Create account</Button>
      </form>
      <p className="mt-4 text-center text-[13px] text-muted">
        By creating an account, you agree to our{" "}
        <Link href="/sign-up" className="font-medium text-primary-ink hover:underline">Terms of Service</Link> and{" "}
        <Link href="/sign-up" className="font-medium text-primary-ink hover:underline">Privacy Policy</Link>.
      </p>
      <p className="mt-6 text-center text-[13px] text-muted">
        Already have an account?{" "}
        <Link href="/sign-in" className="font-medium text-primary-ink hover:underline">Sign in</Link>
      </p>
    </AuthSplit>
  );
}
