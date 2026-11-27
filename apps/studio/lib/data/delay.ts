/** Simulated latency so loading states are exercised. 0 when NEXT_PUBLIC_SAMPLE_DELAY=0. */
export function sampleDelayMs(): number {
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
