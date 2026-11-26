import { Check, CircleAlert, CircleDot, Clock } from "lucide-react";
import type { ReactNode } from "react";

export type Tone = "ok" | "wait" | "danger" | "neutral";

const ICONS = { ok: Check, wait: Clock, danger: CircleAlert, neutral: CircleDot };

/** A status pill: an icon and a word as well as a colour, never the colour alone. */
export function Status({ tone, children, title }: { tone: Tone; children: ReactNode; title?: string }) {
  const Icon = ICONS[tone];
  return (
    <span className={`status status-${tone}`} title={title}>
      <Icon size={13} strokeWidth={2.25} aria-hidden="true" />
      <span>{children}</span>
    </span>
  );
}
