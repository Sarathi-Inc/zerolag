"use client";

import { useEffect, useState, type CSSProperties } from "react";
import { prefersReducedMotion } from "./motion";

// An AI employee doing a job while you do yours.
const JOBS = [
  { i: "IC", task: "chases overdue invoices", you: "close the quarter.", tint: "--ok-soft", ink: "--ok" },
  { i: "LF", task: "replies to every new lead", you: "take the call.", tint: "--accent-soft", ink: "--accent" },
  { i: "SR", task: "answers the support inbox", you: "ship the release.", tint: "--sky-soft", ink: "--sky" },
  { i: "WR", task: "writes the Monday sales report", you: "sleep.", tint: "--rose-soft", ink: "--rose" },
];

/**
 * The hero's rotating line. Decorative (a screen-reader sentence sits next to it), so it is
 * hidden from assistive tech and inert.
 */
export function Rebus() {
  const [k, setK] = useState(0);
  const [swapping, setSwapping] = useState(false);

  useEffect(() => {
    if (prefersReducedMotion()) return;
    let swap: number | undefined;
    const tick = window.setInterval(() => {
      setSwapping(true);
      swap = window.setTimeout(() => {
        setK((n) => (n + 1) % JOBS.length);
        setSwapping(false);
      }, 360);
    }, 3400);
    return () => {
      window.clearInterval(tick);
      window.clearTimeout(swap);
    };
  }, []);

  const job = JOBS[k];
  const tint = { "--tint": `var(${job.tint})`, "--tint-ink": `var(${job.ink})` } as CSSProperties;
  return (
    <p className={swapping ? "rebus swapping" : "rebus"} aria-hidden="true" inert>
      <span className="av" data-swap="" style={tint}>
        <b>{job.i}</b>
      </span>
      <span className="task" data-swap="">
        {job.task}
      </span>
      <span className="while">
        while you <em data-swap="">{job.you}</em>
      </span>
    </p>
  );
}
