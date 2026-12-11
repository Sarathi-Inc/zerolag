"use client";

import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { whileVisible } from "./motion";

const STEPS = [
  "You correct an answer once.",
  "Your correction becomes a saved test.",
  "It proposes a change to its own rules.",
  "It proves the change on every saved test.",
  "You approve. Undo it any time.",
];
export type PartId = "fb" | "rules" | "tests" | "decide";
const PARTS: PartId[] = ["fb", "rules", "tests", "decide"];
// Each step lights the part of the proposal it produces, in its own colour.
const PART_FOR: PartId[] = ["fb", "fb", "rules", "tests", "decide"];
const LIT_FOR = ["--band-rose", "--band-sun", "--band-sky", "--band-ok", "--band-accent"];

/**
 * The learning loop: five steps beside an example improvement proposal. It steps on its own while
 * on screen (never under reduced motion); choosing a step stops it there.
 */
export function LoopStepper({
  intro,
  head,
  parts,
}: {
  intro: ReactNode;
  head: ReactNode;
  parts: Record<PartId, ReactNode>;
}) {
  const [step, setStep] = useState(0);
  const grid = useRef<HTMLDivElement>(null);
  const paused = useRef(false);

  useEffect(() => {
    const el = grid.current;
    if (!el) return;
    return whileVisible(el, () => {
      const t = window.setInterval(() => {
        if (!paused.current) setStep((s) => (s + 1) % STEPS.length);
      }, 2800);
      return () => window.clearInterval(t);
    });
  }, []);

  const choose = (k: number) => {
    paused.current = true;
    setStep(k);
  };

  return (
    <div ref={grid} className="loop-grid" style={{ "--lit": `var(${LIT_FOR[step]})` } as CSSProperties}>
      <div>
        {intro}
        <ol className="loop">
          {STEPS.map((s, j) => (
            <li key={s}>
              <button type="button" aria-pressed={j === step} onClick={() => choose(j)}>
                <span className="num">{j + 1}</span>
                {s}
              </button>
            </li>
          ))}
        </ol>
      </div>
      <article className="proposal" aria-label="Example improvement proposal for the Support replies employee">
        {head}
        {PARTS.map((p) => (
          <section key={p} className={p === PART_FOR[step] ? "part lit" : "part"} data-part={p}>
            {parts[p]}
          </section>
        ))}
      </article>
    </div>
  );
}
