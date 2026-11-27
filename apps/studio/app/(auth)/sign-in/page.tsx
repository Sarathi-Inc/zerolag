"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Eye, EyeOff } from "lucide-react";
import { AuthSplit, FieldError, OrDivider, ProviderButtons } from "@/components/studio/auth-split";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function SignInPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [errors, setErrors] = useState<{ email?: string; password?: string }>({});

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const next: typeof errors = {};
    if (!email.trim()) next.email = "Enter your email";
    else if (!EMAIL_RE.test(email.trim())) next.email = "Enter a valid email";
    if (!password) next.password = "Enter your password";
    setErrors(next);
    if (!next.email && !next.password) router.push("/home");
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
      <h1 className="text-[28px] leading-tight font-semibold text-text">Welcome back</h1>
      <p className="mt-1 mb-6 text-[15px] text-muted">Sign in to your zerolag Agent Studio account</p>
      <ProviderButtons onSelect={() => router.push("/home")} />
      <div className="my-5">
        <OrDivider />
      </div>
      <form aria-label="Sign in" noValidate onSubmit={submit} className="flex flex-col gap-4">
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
          <FieldError id="email-error" message={errors.email} />
        </div>
        <div>
          <label htmlFor="password" className="mb-1.5 block text-[13px] font-medium text-text">Password</label>
          <div className="relative">
            <Input
              id="password"
              type={show ? "text" : "password"}
              autoComplete="current-password"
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
          <div className="mt-2 text-right">
            <Link href="/sign-in" className="text-[13px] font-medium text-primary-ink hover:underline">Forgot password?</Link>
          </div>
        </div>
        <Button type="submit" className="w-full">Sign in</Button>
      </form>
      <p className="mt-6 text-center text-[13px] text-muted">
        Don&apos;t have an account?{" "}
        <Link href="/sign-up" className="font-medium text-primary-ink hover:underline">Sign up</Link>
      </p>
    </AuthSplit>
  );
}
