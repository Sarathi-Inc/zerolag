/** USD as Zerolag shows it: 2 decimals, 4 under a cent (so small model calls don't read as $0.00). */
export function formatUsd(n: number): string {
  const v = Number.isFinite(n) ? n : 0;
  if (v === 0) return "$0.00";
  const abs = Math.abs(v);
  if (abs < 0.00005) return "<$0.0001";
  const fine = Number(abs.toFixed(2)) < 0.01;
  return `${v < 0 ? "-" : ""}$${abs.toFixed(fine ? 4 : 2)}`;
}

/** 950 → "950", 12 400 → "12.4k", 3 200 000 → "3.2M". */
export function compactTokens(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
}
