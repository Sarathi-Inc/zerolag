/**
 * Test and dev override: localStorage "zl-sample-delay" (milliseconds) wins
 * over the build-time setting, so the real-speed path can be exercised in a
 * NEXT_PUBLIC_SAMPLE_DELAY=0 build.
 */
function delayOverride(): number | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem("zl-sample-delay");
    if (raw === null) return null;
    const n = Number(raw);
    return Number.isFinite(n) && n >= 0 ? n : null;
  } catch {
    return null;
  }
}

/** Simulated latency so loading states are exercised. 0 when NEXT_PUBLIC_SAMPLE_DELAY=0. */
export function sampleDelayMs(): number {
  const override = delayOverride();
  if (override !== null) return override;
  if (process.env.NEXT_PUBLIC_SAMPLE_DELAY === "0") return 0;
  return 150 + Math.random() * 250;
}

export async function delay(): Promise<void> {
  const ms = sampleDelayMs();
  if (ms > 0) await new Promise((r) => setTimeout(r, ms));
}

export function clone<T>(v: T): T {
  return structuredClone(v);
}
