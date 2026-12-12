"use client";

import { useEffect } from "react";
import { prefersReducedMotion } from "./motion";

/** What fades up as it scrolls into view. Siblings in one group stagger by their order. */
const TARGETS = [
  ".section .head",
  ".loop-grid > *",
  ".promise",
  ".compare-wrap",
  ".stack .layer",
  ".calls > *",
  ".faq > *",
  ".faq-list details",
  ".closing .wrap > *",
].join(", ");

/**
 * Fades the landing's sections up as they scroll into view, once each. Without JavaScript, or under
 * reduced motion, nothing is hidden: the hidden state needs the `.reveal-on` class this adds, and
 * anything already on screen when it runs is left alone so nothing blinks out after load.
 */
export function ScrollReveal() {
  useEffect(() => {
    const root = document.querySelector<HTMLElement>(".zl-landing");
    if (!root || prefersReducedMotion() || !("IntersectionObserver" in window)) return;

    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (!e.isIntersecting) continue;
          e.target.classList.add("in");
          io.unobserve(e.target);
        }
      },
      { rootMargin: "0px 0px -8% 0px", threshold: 0.12 },
    );

    const els = Array.from(root.querySelectorAll<HTMLElement>(TARGETS));
    for (const el of els) {
      if (el.getBoundingClientRect().top < window.innerHeight) continue;
      const order = el.parentElement ? Array.prototype.indexOf.call(el.parentElement.children, el) : 0;
      el.style.setProperty("--rv-i", String(Math.min(order, 6)));
      el.classList.add("rv");
      io.observe(el);
    }
    root.classList.add("reveal-on");

    return () => {
      io.disconnect();
      root.classList.remove("reveal-on");
      for (const el of els) el.classList.remove("rv", "in");
    };
  }, []);

  return null;
}
