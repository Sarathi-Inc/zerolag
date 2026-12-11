"use client";

import { useEffect, useState } from "react";
import { prefersReducedMotion } from "./motion";

// What people hand over, typed into the example ask box.
const ASKS = [
  "Every Monday, send me last week's sales numbers",
  "Chase invoices that are 30 days overdue",
  "Reply to new leads within the hour",
];

export function TypedAsk() {
  const [text, setText] = useState(ASKS[0]);

  useEffect(() => {
    if (prefersReducedMotion()) return;
    let a = 0;
    let full = ASKS[0];
    let pos = full.length;
    let deleting = true;
    let timer: number;
    const tick = () => {
      if (deleting) {
        pos -= 1;
        setText(full.slice(0, pos));
        if (pos <= 0) {
          deleting = false;
          a = (a + 1) % ASKS.length;
          full = ASKS[a];
        }
        timer = window.setTimeout(tick, 18);
      } else {
        pos += 1;
        setText(full.slice(0, pos));
        if (pos >= full.length) {
          deleting = true;
          timer = window.setTimeout(tick, 2800);
          return;
        }
        timer = window.setTimeout(tick, 42);
      }
    };
    timer = window.setTimeout(tick, 2800);
    return () => window.clearTimeout(timer);
  }, []);

  return <span className="typed">{text}</span>;
}
