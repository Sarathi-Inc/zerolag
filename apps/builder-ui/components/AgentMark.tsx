import type { CSSProperties } from "react";
import { markFor } from "@/lib/mark";

// The agent's own tile. Decorative: the name is always shown beside it.
export function AgentMark({ id, size = 34 }: { id: string; size?: 20 | 28 | 34 | 48 }) {
  const m = markFor(id);
  const style = {
    "--mark-from": m.from,
    "--mark-to": m.to,
    "--mark-dark-from": m.darkFrom,
    "--mark-dark-to": m.darkTo,
    "--mark-angle": `${m.angle}deg`,
  } as CSSProperties;
  return <span className={`mark mark-${size}`} style={style} aria-hidden="true" />;
}
