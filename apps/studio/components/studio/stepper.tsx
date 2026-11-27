import { Check } from "lucide-react";
import { cn } from "@/lib/utils";

export function Stepper({ steps, current }: { steps: string[]; current: number }) {
  return (
    <ol aria-label="Progress" className="flex items-start">
      {steps.map((label, i) => {
        const done = i < current;
        const active = i === current;
        return (
          <li
            key={label}
            aria-current={active ? "step" : undefined}
            className="relative flex flex-1 flex-col items-center gap-2 text-[13px]"
          >
            {i > 0 ? (
              <span
                aria-hidden="true"
                className={cn(
                  "absolute top-3 right-1/2 h-px w-full",
                  i <= current ? "bg-primary" : "bg-border",
                )}
              />
            ) : null}
            <span
              className={cn(
                "relative z-10 flex size-6 items-center justify-center rounded-full border-2 bg-surface",
                done || active ? "border-primary" : "border-input",
              )}
            >
              {done ? (
                <Check className="size-3.5 text-primary" strokeWidth={3} />
              ) : active ? (
                <span className="size-2.5 rounded-full bg-primary" />
              ) : null}
            </span>
            <span className={cn(active ? "font-medium text-text" : "text-muted")}>{label}</span>
            <span className="sr-only">{done ? "(completed)" : active ? "(current step)" : ""}</span>
          </li>
        );
      })}
    </ol>
  );
}
