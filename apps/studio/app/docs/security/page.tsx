import type { Metadata } from "next";
import { Security } from "@/components/docs/security";
import { DocsTitle } from "@/components/docs/prose";

export const metadata: Metadata = { title: "Security" };

export default function SecurityPage() {
  return (
    <>
      <DocsTitle
        title="Security"
        lead="What a personal token can do, what waits for you, and what to check before you hand work over."
      />
      <Security />
    </>
  );
}
