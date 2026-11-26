// Each agent's mark: a two-colour tile drawn from its ID, so the same agent looks the same on every
// screen. The palette is earthy and low-key on purpose: the mark is the one bold thing, not a rainbow.

export type Mark = { from: string; to: string; darkFrom: string; darkTo: string; angle: number };

// [from, to] in light mode, then [from, to] in dark mode (a touch deeper, so it doesn't glow).
const PAIRS: [string, string, string, string][] = [
  ["#5E7F62", "#A8BFA0", "#4E6B52", "#87A07F"], // sage
  ["#B9825A", "#E2C3A2", "#9A6A47", "#C29F7E"], // clay
  ["#3F5E73", "#93AEBF", "#344F61", "#77919F"], // slate
  ["#8A6E3E", "#D6C18E", "#735B32", "#B3A072"], // ochre
  ["#4B6B3A", "#B4C98F", "#3F5A31", "#94A875"], // moss
  ["#8A8F86", "#C9CCC3", "#6E7369", "#A3A69D"], // stone
  ["#9A4E3A", "#DDA48C", "#80402F", "#B98670"], // rust
  ["#5B5874", "#B3AFC6", "#4B4862", "#928EA6"], // dusk
];
const ANGLES = [45, 135, 200, 300];

/** FNV-1a, 32-bit: small, fast and well spread for short IDs. */
function fnv1a(text: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash >>> 0;
}

export function markFor(id: string): Mark {
  const hash = fnv1a(id);
  const [from, to, darkFrom, darkTo] = PAIRS[hash % PAIRS.length];
  return { from, to, darkFrom, darkTo, angle: ANGLES[(hash >>> 8) % ANGLES.length] };
}
