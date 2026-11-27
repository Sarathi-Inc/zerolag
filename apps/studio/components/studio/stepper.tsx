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
                  "absolute top-3 right-[calc(50%+16px)] h-px w-[calc(100%-32px)]",
                  i <= current ? "bg-primary" : "bg-border",
                )}
              />
            ) : null}
            <span
              className={cn(
                "flex size-6 items-center justify-center rounded-full border-2",
                done ? "border-primary bg-primary-solid" : active ? "border-primary bg-surface" : "border-input bg-surface",
              )}
            >
              {done ? <Check className="size-3.5 text-primary-foreground" strokeWidth={3} aria-hidden="true" /> : null}
              {active ? <span className="size-2.5 rounded-full bg-primary-solid" /> : null}
            </span>
            <span className={cn(active ? "font-medium text-text" : "text-muted")}>{label}</span>
            <span className="sr-only">{done ? "(completed)" : active ? "(current step)" : ""}</span>
          </li>
        );
      })}
    </ol>
  );
}
