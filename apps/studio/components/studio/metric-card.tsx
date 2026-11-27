import { ArrowDown, ArrowUp } from "lucide-react";

export function MetricCard({
  label,
  value,
  delta,
}: {
  label: string;
  value: string;
  delta?: { direction: "up" | "down"; text: string };
}) {
  const Arrow = delta?.direction === "down" ? ArrowDown : ArrowUp;
  return (
    <div className="rounded-card border border-border bg-surface p-5">
      <p className="text-[13px] text-muted">{label}</p>
      <p className="mt-1 text-[28px] leading-tight font-semibold text-text">{value}</p>
      {delta ? (
        <p className="mt-2 inline-flex items-center gap-1 text-[13px] font-medium text-text">
          <Arrow className="size-3.5 text-success" aria-hidden="true" />
          {delta.text}
        </p>
      ) : null}
    </div>
  );
}
