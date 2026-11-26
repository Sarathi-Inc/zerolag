import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import "@fontsource-variable/inter";
import "@fontsource-variable/source-serif-4";
import "../styles/tokens.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "Agent Builder",
  description: "Describe an agent, review what it may do, and publish it.",
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#F3F3EF" },
    { media: "(prefers-color-scheme: dark)", color: "#141816" },
  ],
};

// Before paint: apply the theme the person chose in this browser, if any (lib/theme.ts is the
// tested version of the same rule). Storage can throw in private mode: then the system decides.
const themeScript = `try{var t=localStorage.getItem("ab.theme");if(t==="light"||t==="dark")document.documentElement.dataset.theme=t}catch(e){}`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
