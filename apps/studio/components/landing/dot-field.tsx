"use client";

import { useEffect, useRef } from "react";
import { whileVisible } from "./motion";

/**
 * The closing band's Chittansh dot field, drifting in slow rings. It draws one still frame, and
 * only moves while on screen (never under reduced motion).
 */
export function DotField() {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const field = ref.current;
    const ctx = field?.getContext("2d");
    if (!field || !ctx) return;
    let w = 0;
    let h = 0;
    const draw = (t: number) => {
      ctx.clearRect(0, 0, w, h);
      const gap = 22;
      const span = Math.max(w, h) || 1;
      for (let y = gap / 2; y < h; y += gap) {
        for (let x = gap / 2; x < w; x += gap) {
          const d = Math.hypot(x - w / 2, y - h * 0.62) / span;
          const wave = Math.sin(d * 20 - t / 900) * 0.5 + 0.5;
          const a = Math.max(0, 0.05 + 0.24 * wave * (1 - d * 1.2));
          ctx.fillStyle = `rgba(255,255,255,${a.toFixed(3)})`;
          ctx.beginPath();
          ctx.arc(x, y, 1.15, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    };
    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = field.clientWidth;
      h = field.clientHeight;
      field.width = Math.round(w * dpr);
      field.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      draw(performance.now());
    };
    resize();
    window.addEventListener("resize", resize);
    const stopMotion = whileVisible(field, () => {
      let raf = window.requestAnimationFrame(function frame(t) {
        draw(t);
        raf = window.requestAnimationFrame(frame);
      });
      return () => window.cancelAnimationFrame(raf);
    });
    return () => {
      stopMotion();
      window.removeEventListener("resize", resize);
    };
  }, []);

  return <canvas ref={ref} aria-hidden="true" />;
}
