import Link from "next/link";
import { BarChart3, CalendarClock, Headset, Zap, type LucideIcon } from "lucide-react";
import type { Template } from "@/lib/data";

const ICONS: Record<Template["icon"], LucideIcon> = {
  headset: Headset,
  chart: BarChart3,
  zap: Zap,
  calendar: CalendarClock,
};

const CARD =
  "group flex h-full w-full flex-col gap-3 rounded-card border border-border bg-surface p-4 text-left transition-colors duration-150 hover:border-primary/50 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function Body({ template, cta }: { template: Template; cta?: string }) {
  const Icon = ICONS[template.icon];
  return (
    <>
      <span className="flex size-9 items-center justify-center rounded-input bg-primary-soft text-primary">
        <Icon className="size-[18px]" aria-hidden="true" />
      </span>
      <span className="block">
        <span className="block text-[15px] font-semibold text-text">{template.name}</span>
        <span className="mt-0.5 block text-[13px] text-muted">{template.description}</span>
      </span>
      {cta ? <span className="mt-auto text-[13px] font-medium text-primary">{cta}</span> : null}
    </>
  );
}

/** Compact card on Home: fills the composer. */
export function TemplateCard({ template, onSelect }: { template: Template; onSelect: (t: Template) => void }) {
  return (
    <button type="button" className={CARD} onClick={() => onSelect(template)}>
      <Body template={template} />
    </button>
  );
}

/** Gallery card on Templates: shows the starter prompt and links to Home. */
export function TemplateGalleryCard({ template }: { template: Template }) {
  return (
    <li className="flex flex-col gap-3 rounded-card border border-border bg-surface p-5">
      <Body template={template} />
      <p className="text-[13px] text-muted">{template.prompt}</p>
      <Link
        href={`/home?prompt=${encodeURIComponent(template.prompt)}`}
        className="mt-auto inline-flex h-9 w-fit items-center rounded-button border border-border px-3 text-[13px] font-medium text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        Use template
      </Link>
    </li>
  );
}
