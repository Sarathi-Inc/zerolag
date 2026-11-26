// WCAG 2.2 contrast, and a reader for styles/tokens.css, so a unit test can hold every colour
// pair to its floor (text 4.5:1, control edges and focus 3:1).

function channel(hex: string, at: number): number {
  const c = parseInt(hex.slice(at, at + 2), 16) / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function luminance(hex: string): number {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) throw new Error(`not a #RRGGBB colour: ${hex}`);
  return 0.2126 * channel(hex, 1) + 0.7152 * channel(hex, 3) + 0.0722 * channel(hex, 5);
}

/** The WCAG contrast ratio of two `#RRGGBB` colours, from 1 to 21. */
export function contrast(fg: string, bg: string): number {
  const [a, b] = [luminance(fg), luminance(bg)].sort((x, y) => y - x);
  return (a + 0.05) / (b + 0.05);
}

type Tokens = Record<string, string>;

function block(css: string, selector: RegExp): Tokens {
  const match = selector.exec(css);
  if (!match) throw new Error(`no block for ${selector}`);
  const body = css.slice(match.index + match[0].length, css.indexOf("}", match.index));
  const out: Tokens = {};
  for (const [, name, value] of body.matchAll(/--([a-z-]+)\s*:\s*(#[0-9A-Fa-f]{6})\s*;/g)) {
    out[name] = value;
  }
  return out;
}

/** The colour tokens of each mode: `:root`, `:root[data-theme="dark"]`, and the system-dark block. */
export function readTokens(css: string): { light: Tokens; dark: Tokens; system: Tokens } {
  return {
    light: block(css, /(?:^|\n):root\s*\{/),
    dark: block(css, /\n:root\[data-theme="dark"\]\s*\{/),
    system: block(css, /:root:not\(\[data-theme="light"\]\)\s*\{/),
  };
}
