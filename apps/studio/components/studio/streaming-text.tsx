"use client";

import { useEffect, useRef, useState } from "react";
import { sampleDelayMs } from "@/lib/data";
import { REDUCED_MOTION } from "@/lib/use-media-query";

const DURATION_MS = 600;

/**
 * Reveals text word by word over about 600 ms, or at once under reduced motion
 * and when sample delays are off. The finished text lands in a polite live
 * region, so screen readers hear each message once, when it completes.
 */
export function StreamingText({
  text,
  animate,
  onDone,
  className,
}: {
  text: string;
  /** false shows the text at once (e.g. a restored message) */
  animate: boolean;
  onDone?: () => void;
  className?: string;
}) {
  const [shown, setShown] = useState(animate ? 0 : Infinity);
  const words = text.split(/(\s+)/);
  const done = shown >= words.length;
  const doneRef = useRef(onDone);
  useEffect(() => {
    doneRef.current = onDone;
  });

  useEffect(() => {
    if (!animate) return;
    const instant =
      sampleDelayMs() === 0 || (typeof window !== "undefined" && window.matchMedia(REDUCED_MOTION).matches);
    const total = text.split(/(\s+)/).length;
    let frame = 0;
    const start = performance.now();
    const tick = (now: number) => {
      const n = instant ? total : Math.ceil(((now - start) / DURATION_MS) * total);
      setShown(n);
      if (n < total) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [animate, text]);

  useEffect(() => {
    if (done) doneRef.current?.();
  }, [done]);

  return (
    <span aria-live="polite" aria-busy={!done} className={className}>
      {done ? text : <span aria-hidden="true">{words.slice(0, shown).join("")}</span>}
    </span>
  );
}
