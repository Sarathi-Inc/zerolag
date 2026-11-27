"use client";

import { useState } from "react";
import { Globe, X } from "lucide-react";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

const DOMAIN = /^(?:\*\.)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$/;

/** Lower-cases and strips a protocol or path, then checks the host looks like a domain. */
export function parseDomain(raw: string): string | null {
  const d = raw.trim().toLowerCase().replace(/^https?:\/\//, "").replace(/\/.*$/, "");
  return DOMAIN.test(d) ? d : null;
}

export function DomainList({
  domains,
  disabled,
  onChange,
}: {
  domains: string[];
  disabled?: boolean;
  onChange: (domains: string[]) => void;
}) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);

  function add() {
    const d = parseDomain(value);
    if (!d) return setError("Enter a valid domain, like example.com");
    if (domains.includes(d)) return setError("That domain is already allowed");
    onChange([...domains, d]);
    setValue("");
    setError(null);
  }

  return (
    <div className="flex flex-col gap-3">
      {domains.length > 0 ? (
        <ul className="divide-y divide-border rounded-input border border-border">
          {domains.map((d) => (
            <li key={d} className="flex items-center gap-2 py-1.5 pr-1.5 pl-3">
              <Globe className="size-4 shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate text-[15px] text-text">{d}</span>
              <Button
                variant="tertiary"
                size="icon"
                className="size-8 shrink-0"
                disabled={disabled}
                aria-label={`Remove ${d}`}
                onClick={() => onChange(domains.filter((x) => x !== d))}
              >
                <X aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-[13px] text-muted">No domains yet. The agent cannot open any website.</p>
      )}
      <form
        className="flex gap-2"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          add();
        }}
      >
        <Input
          aria-label="Add a domain"
          placeholder="example.com"
          value={value}
          disabled={disabled}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "domain-error" : undefined}
          onChange={(e) => {
            setValue(e.target.value);
            setError(null);
          }}
        />
        <Button type="submit" variant="secondary" disabled={disabled}>
          Add domain
        </Button>
      </form>
      {error ? <FieldError id="domain-error">{error}</FieldError> : null}
    </div>
  );
}
