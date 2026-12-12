import { redirect } from "next/navigation";

/** Old links to one collection open it on the Knowledge page. */
export default async function Page({ params }: { params: Promise<{ kbId: string }> }) {
  const { kbId } = await params;
  redirect(`/knowledge?kb=${encodeURIComponent(kbId)}`);
}
