"use client";

import { useId, useState, useSyncExternalStore } from "react";
import { Eye, EyeOff } from "lucide-react";
import { Input } from "@/components/ui/input";
import { FieldError } from "./field-error";

/** False while server-rendering and until React has attached on the client. */
export function useHydrated(): boolean {
  return useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** Returns an error message, or undefined when the email is fine. */
export function validateEmail(value: string): string | undefined {
  if (!value.trim()) return "Enter your email";
  if (!EMAIL_RE.test(value.trim())) return "Enter a valid email";
  return undefined;
}

export function PasswordField({
  value,
  onChange,
  error,
  autoComplete,
  label = "Password",
  below,
}: {
  value: string;
  onChange: (v: string) => void;
  error?: string;
  autoComplete: "current-password" | "new-password";
  label?: string;
  /** extra content under the field (e.g. the forgot-password link) */
  below?: React.ReactNode;
}) {
  const id = useId();
  const [show, setShow] = useState(false);
  const errId = `${id}-error`;
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block text-[13px] font-medium text-text">{label}</label>
      <div className="relative">
        <Input
          id={id}
          type={show ? "text" : "password"}
          autoComplete={autoComplete}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          aria-invalid={!!error}
          aria-describedby={error ? errId : undefined}
          className="pr-10"
        />
        <button
          type="button"
          onClick={() => setShow((s) => !s)}
          aria-label={show ? "Hide password" : "Show password"}
          className="absolute inset-y-0 right-0 flex w-10 items-center justify-center rounded-input text-muted outline-none hover:text-text focus-visible:ring-2 focus-visible:ring-primary"
        >
          {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
        </button>
      </div>
      {error ? <FieldError id={errId}>{error}</FieldError> : null}
      {below}
    </div>
  );
}
