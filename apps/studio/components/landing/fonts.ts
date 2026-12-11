import localFont from "next/font/local";

// The landing's type, vendored in ./fonts (latin subsets from Fontsource; all three are OFL, licences
// alongside), so building the Studio never reaches out to a font service. Each one is exposed as a
// CSS variable on the `.zl-landing` wrapper; landing.css builds --sans, --serif and --mono from them.
export const landingSans = localFont({
  src: "./fonts/manrope-latin-wght.woff2",
  weight: "200 800",
  style: "normal",
  display: "swap",
  variable: "--font-zl-sans",
});

export const landingSerif = localFont({
  src: "./fonts/libre-baskerville-latin-400-italic.woff2",
  weight: "400",
  style: "italic",
  display: "swap",
  variable: "--font-zl-serif",
});

export const landingMono = localFont({
  src: "./fonts/jetbrains-mono-latin-wght.woff2",
  weight: "100 800",
  style: "normal",
  display: "swap",
  variable: "--font-zl-mono",
  // Glyphs outside the latin subset (→, …) fall through to ui-monospace, as in the draft,
  // instead of a metric-adjusted Arial.
  adjustFontFallback: false,
});

export const landingFontVariables = `${landingSans.variable} ${landingSerif.variable} ${landingMono.variable}`;
