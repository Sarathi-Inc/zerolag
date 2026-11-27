import { Check } from "lucide-react";

/** The assistant's short summary of what it will build. */
export function ChecklistSummary({ items, label = "Proposed plan" }: { items: string[]; label?: string }) {
  return (
    <ul
      aria-label={label}
      className="flex flex-col gap-2 rounded-card bg-surface-muted px-4 py-3 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200"
    >
      {items.map((item) => (
        <li key={item} className="flex items-start gap-3 text-[15px] leading-6 text-text">
          <Check className="mt-1 size-4 shrink-0 text-text" aria-hidden="true" />
          {item}
        </li>
      ))}
    </ul>
  );
}
