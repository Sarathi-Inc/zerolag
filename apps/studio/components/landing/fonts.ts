import { JetBrains_Mono, Libre_Baskerville, Manrope } from "next/font/google";

// The landing's type, self-hosted at build (all three are OFL). Each one is exposed as a CSS
// variable on the `.zl-landing` wrapper; landing.css builds --sans, --serif and --mono from them.
export const landingSans = Manrope({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-zl-sans",
});

export const landingSerif = Libre_Baskerville({
  subsets: ["latin"],
  weight: "400",
  style: "italic",
  variable: "--font-zl-serif",
});

export const landingMono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-zl-mono",
  // Glyphs outside the latin subset (→, …) fall through to ui-monospace, as in the draft,
  // instead of a metric-adjusted Arial.
  adjustFontFallback: false,
});

export const landingFontVariables = `${landingSans.variable} ${landingSerif.variable} ${landingMono.variable}`;
