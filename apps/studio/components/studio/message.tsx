import type { ReactNode } from "react";
import { LogoMark } from "./logo";
import { cn } from "@/lib/utils";

/** One chat turn. User turns sit right in a soft bubble; assistant turns sit left with the logo mark. */
export function Message({
  role,
  children,
  continued = false,
  initial = "A",
  author,
  via,
}: {
  role: "user" | "assistant";
  children: ReactNode;
  /** an assistant turn that follows another: no second avatar, tighter spacing */
  continued?: boolean;
  /** user avatar letter */
  initial?: string;
  /** a builder message a collaborator wrote: their email, shown above it */
  author?: string;
  /** a builder message that came from an AI tool: "From outside · {token name}", shown as is */
  via?: string;
}) {
  if (role === "user") {
    return (
      <div data-testid="message" data-role="user" className="flex justify-end gap-3">
        <div className="max-w-[min(560px,85%)] rounded-card bg-primary-soft px-4 py-3 text-[15px] leading-6 whitespace-pre-wrap text-text">
          {via ? (
            <p className="mb-1 truncate text-xs font-medium text-muted">{via}</p>
          ) : author ? (
            <p className="mb-1 truncate text-xs font-medium text-muted">From {author}</p>
          ) : null}
          {children}
        </div>
        <span
          aria-hidden="true"
          className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary-soft text-[13px] font-semibold text-primary-ink"
        >
          {!via && author ? author.charAt(0).toUpperCase() : initial}
        </span>
      </div>
    );
  }
  return (
    <div data-testid="message" data-role="assistant" className={cn("flex gap-3", continued && "-mt-2")}>
      {continued ? (
        <span aria-hidden="true" className="w-8 shrink-0" />
      ) : (
        <span
          aria-hidden="true"
          className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary-soft"
        >
          <LogoMark className="size-4" />
        </span>
      )}
      <div className="flex min-w-0 max-w-[680px] flex-1 flex-col gap-3 pt-1 text-[15px] leading-6 text-text">
        {children}
      </div>
    </div>
  );
}
