/** True when the visitor asked for less motion; the landing's moving parts then stay at rest. */
export function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * Runs `start` while `el` is on screen, and never under reduced motion. `start` returns its own
 * stop. Returns a cleanup that stops everything (for a useEffect).
 */
export function whileVisible(el: Element, start: () => () => void): () => void {
  if (prefersReducedMotion()) return () => {};
  if (!("IntersectionObserver" in window)) return start();
  let stop: (() => void) | null = null;
  const io = new IntersectionObserver((entries) => {
    const on = entries.some((e) => e.isIntersecting);
    if (on && !stop) stop = start();
    else if (!on && stop) {
      stop();
      stop = null;
    }
  });
  io.observe(el);
  return () => {
    io.disconnect();
    stop?.();
    stop = null;
  };
}
