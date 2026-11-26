import type { Metadata } from "next";
import { Board } from "./board";

// Every Studio component, in both modes, for review. Not linked from the app.
export const metadata: Metadata = {
  title: "Design system · Agent Builder",
  robots: { index: false, follow: false },
};

export default function DesignPage() {
  return <Board />;
}
