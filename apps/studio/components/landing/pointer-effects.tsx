"use client";

import { useEffect } from "react";
import { prefersReducedMotion } from "./motion";

const MAGNETS = ".hero-cta > a";
const SPOTLIT = ".promise, .layer";
/** How far a magnetic button leans toward the cursor, as a share of the cursor's offset, and its cap. */
const PULL = 0.22;
const MAX_PULL = 8;
/** The product window's largest tilt, in degrees. */
const TILT = 5;

/**
 * Hover motion on the landing, for a mouse only (never touch, never under reduced motion): a glow that
 * follows the cursor across the hero, the product window tilting toward it, a spotlight on the promise
 * cards and ownership layers, and the main buttons leaning toward it. Everything is CSS variables set
 * here and drawn in landing.css; one pointer listener, at most one update per frame.
 */
export function PointerEffects() {
  useEffect(() => {
    const root = document.querySelector<HTMLElement>(".zl-landing");
    if (!root || prefersReducedMotion() || !window.matchMedia("(hover: hover) and (pointer: fine)").matches) return;

    const hero = root.querySelector<HTMLElement>(".hero");
    const win = root.querySelector<HTMLElement>(".hero .window");
    let magnet: HTMLElement | null = null;
    let frame = 0;
    let last: PointerEvent | null = null;

    const resetMagnet = () => {
      magnet?.style.setProperty("--mag-x", "0px");
      magnet?.style.setProperty("--mag-y", "0px");
      magnet = null;
    };
    const resetWindow = () => {
      if (!win) return;
      win.classList.remove("tilting");
      win.style.setProperty("--tilt-x", "0deg");
      win.style.setProperty("--tilt-y", "0deg");
    };

    const update = () => {
      frame = 0;
      const e = last;
      if (!e) return;
      const target = e.target instanceof Element ? e.target : null;

      if (hero) {
        const r = hero.getBoundingClientRect();
        const inside = e.clientY >= r.top && e.clientY <= r.bottom;
        hero.classList.toggle("lit", inside);
        if (inside) {
          hero.style.setProperty("--hx", `${e.clientX - r.left}px`);
          hero.style.setProperty("--hy", `${e.clientY - r.top}px`);
        }
      }

      if (win) {
        const r = win.getBoundingClientRect();
        const pad = 60;
        const near =
          e.clientX > r.left - pad && e.clientX < r.right + pad && e.clientY > r.top - pad && e.clientY < r.bottom + pad;
        if (near) {
          const nx = Math.max(-0.5, Math.min(0.5, (e.clientX - r.left) / r.width - 0.5));
          const ny = Math.max(-0.5, Math.min(0.5, (e.clientY - r.top) / r.height - 0.5));
          win.classList.add("tilting");
          win.style.setProperty("--tilt-x", `${(-ny * TILT).toFixed(2)}deg`);
          win.style.setProperty("--tilt-y", `${(nx * TILT).toFixed(2)}deg`);
          win.style.setProperty("--gx", `${e.clientX - r.left}px`);
          win.style.setProperty("--gy", `${e.clientY - r.top}px`);
        } else if (win.classList.contains("tilting")) resetWindow();
      }

      const lit = target?.closest<HTMLElement>(SPOTLIT);
      if (lit) {
        const r = lit.getBoundingClientRect();
        lit.style.setProperty("--sx", `${e.clientX - r.left}px`);
        lit.style.setProperty("--sy", `${e.clientY - r.top}px`);
      }

      const m = target?.closest<HTMLElement>(MAGNETS) ?? null;
      if (m !== magnet) resetMagnet();
      if (m) {
        magnet = m;
        const r = m.getBoundingClientRect();
        const clamp = (v: number) => Math.max(-MAX_PULL, Math.min(MAX_PULL, v * PULL));
        m.style.setProperty("--mag-x", `${clamp(e.clientX - (r.left + r.width / 2)).toFixed(1)}px`);
        m.style.setProperty("--mag-y", `${clamp(e.clientY - (r.top + r.height / 2)).toFixed(1)}px`);
      }
    };

    const onMove = (e: PointerEvent) => {
      if (e.pointerType !== "mouse") return;
      last = e;
      if (!frame) frame = requestAnimationFrame(update);
    };
    const onLeave = () => {
      last = null;
      hero?.classList.remove("lit");
      resetWindow();
      resetMagnet();
    };

    root.addEventListener("pointermove", onMove, { passive: true });
    root.addEventListener("pointerleave", onLeave);
    return () => {
      root.removeEventListener("pointermove", onMove);
      root.removeEventListener("pointerleave", onLeave);
      if (frame) cancelAnimationFrame(frame);
      onLeave();
    };
  }, []);

  return null;
}
