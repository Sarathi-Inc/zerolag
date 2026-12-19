import type { Metadata } from "next";
import type { ReactNode } from "react";
import { DocsHeader } from "@/components/docs/prose";

export const metadata: Metadata = {
  title: { default: "Docs · Zerolag", template: "%s · Zerolag docs" },
  description: "Build and run AI employees with Zerolag from your own AI tool.",
};

// Public: outside `(studio)`, so no session guard. Readable signed out.
export default function DocsLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col bg-background text-text">
      <DocsHeader />
      <main className="mx-auto flex w-full max-w-[1040px] flex-1 flex-col gap-10 px-4 pt-10 pb-20 sm:px-6 sm:pt-14">{children}</main>
    </div>
  );
}
