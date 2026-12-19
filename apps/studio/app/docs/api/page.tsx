import type { Metadata } from "next";
import { ApiReference } from "@/components/docs/api-reference";
import { DocsTitle } from "@/components/docs/prose";

export const metadata: Metadata = { title: "API" };

export default function ApiPage() {
  return (
    <>
      <DocsTitle
        title="API and MCP reference"
        lead="Every call your AI tool can make with a personal token, the permission it needs, and what waits for you. Built from Zerolag's own code, so it matches this server."
      />
      <ApiReference />
    </>
  );
}
