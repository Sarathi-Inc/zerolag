"use client";

import { useEffect, useRef, useState } from "react";
import { whileVisible } from "./motion";

// The rented model changes; the employee stays.
const MODELS = ["Claude", "GPT", "your own model"];

export function ModelName() {
  const ref = useRef<HTMLSpanElement>(null);
  const [m, setM] = useState(0);
  const [out, setOut] = useState(false);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    return whileVisible(el, () => {
      let swap: number | undefined;
      const t = window.setInterval(() => {
        setOut(true);
        swap = window.setTimeout(() => {
          setM((n) => (n + 1) % MODELS.length);
          setOut(false);
        }, 300);
      }, 2400);
      return () => {
        window.clearInterval(t);
        window.clearTimeout(swap);
        setOut(false);
      };
    });
  }, []);

  return (
    <span ref={ref} className={out ? "model-name out" : "model-name"}>
      {MODELS[m]}
    </span>
  );
}
